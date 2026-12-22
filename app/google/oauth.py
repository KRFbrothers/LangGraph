"""Owner ke Gmail aur Calendar ke liye Google login (OAuth).

Ye kaise kaam karta hai (simple shabdon mein):
1. Tum test page par "Google connect karo" dabate ho. App tumhe Google ki
   permission wali screen par bhejta hai.
2. Tum wahan khud "Allow" dabate ho. Google wapas app par bhejta hai, ek
   ek-baar-wale "code" ke saath.
3. App us code ke badle Google se ek "refresh token" leta hai. Ye ek lambi
   chaabi hai jisse app baad mein bina tumhare login ke naya "access token"
   (1 ghante wali chhoti chaabi) le sakta hai.
4. Refresh token sirf ek baar screen par dikhta hai. Tum use Cloud Run mein
   GOOGLE_REFRESH_TOKEN secret ke roop mein daalte ho. App use kahin save
   nahi karta (na DB, na git).

Permissions GOOGLE_WRITE_ENABLED par depend karti hain:
- false (default): sirf 2, gmail.readonly aur calendar.readonly. App mail
  bhej, delete ya calendar badal nahi sakta. Aaj jaisa.
- true (Phase 5): upar ki 2 + gmail.compose (draft banana) aur
  calendar.events (event banana). Dhyaan: Google ke hisaab se gmail.compose
  send bhi allow karta hai (sirf-draft wala scope hota hi nahi). Isliye send
  ki rok code mein hai: GmailWriter mein send ka function hi nahi hai.

Nayi pip dependency nahi: Google se baat httpx se seedhi hoti hai (Drive jaisa).
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx
import jwt

GMAIL_READONLY = "https://www.googleapis.com/auth/gmail.readonly"
CALENDAR_READONLY = "https://www.googleapis.com/auth/calendar.readonly"
GMAIL_COMPOSE = "https://www.googleapis.com/auth/gmail.compose"  # Phase 5: sirf draft
CALENDAR_EVENTS = "https://www.googleapis.com/auth/calendar.events"  # Phase 5: event banana
# Read-only mode (default). Purana naam SCOPES isi ka hai.
READ_SCOPES = [GMAIL_READONLY, CALENDAR_READONLY]
SCOPES = READ_SCOPES
WRITE_SCOPES = [GMAIL_COMPOSE, CALENDAR_EVENTS]

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GMAIL_PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"

STATE_PURPOSE = "google_connect"
STATE_TTL_MINUTES = 10
# Token expire hone se itne second pehle hi naya le lo (beech mein expire na ho).
EXPIRY_MARGIN_SECONDS = 60


class GoogleAuthError(Exception):
    """User ko dikhane layak wajah, Hinglish mein."""


@dataclass
class TokenGrant:
    """Google ne code ke badle jo diya."""

    access_token: str
    refresh_token: str | None
    expires_in: int
    scopes: set[str] = field(default_factory=set)


def scopes_for(write_enabled: bool) -> list[str]:
    """Google screen par kaunsi permissions maangni hain. Flag off = sirf 2 read."""
    return READ_SCOPES + WRITE_SCOPES if write_enabled else list(READ_SCOPES)


def missing_scopes(granted: set[str], required: list[str] | None = None) -> list[str]:
    """Google ki screen par koi box untick kiya ho to wo yahan dikhega.

    required na do to sirf 2 read scopes check hote hain (purana behaviour).
    """
    return [s for s in (required or READ_SCOPES) if s not in granted]


# ---------- state: "ye request sach mein owner ne shuru ki thi" ----------
# Google wapas bhejte waqt state ko waise ka waisa lautata hai. Hum usme ek
# chhota signed token rakhte hain (JWT_SECRET se), 10 minute ke liye. Isme
# sub "google-connect" hai, owner ka email nahi, taaki ye kabhi login token
# ki tarah kaam na kare.


def make_state(secret: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": "google-connect",
        "purpose": STATE_PURPOSE,
        "iat": now,
        "exp": now + timedelta(minutes=STATE_TTL_MINUTES),
    }
    return jwt.encode(payload, secret, "HS256")


def check_state(state: str | None, secret: str) -> None:
    if not state:
        raise GoogleAuthError("Request adhoori hai (state nahi mila). Test page se dobara shuru karo.")
    try:
        payload = jwt.decode(state, secret, algorithms=["HS256"])
    except jwt.ExpiredSignatureError as exc:
        raise GoogleAuthError("10 minute se zyada ho gaye. Test page se dobara shuru karo.") from exc
    except jwt.PyJWTError as exc:
        raise GoogleAuthError("Ye request test page se shuru nahi hui thi. Dobara shuru karo.") from exc
    if payload.get("purpose") != STATE_PURPOSE:
        raise GoogleAuthError("Ye request test page se shuru nahi hui thi. Dobara shuru karo.")


def _google_error(r: httpx.Response, what: str) -> GoogleAuthError:
    try:
        body = r.json()
    except ValueError:
        body = {}
    err = body.get("error") if isinstance(body, dict) else None
    if isinstance(err, dict):  # Gmail API ka error shape
        text = str(err.get("message", "")).lower()
        if r.status_code == 403 and ("has not been used" in text or "disabled" in text):
            return GoogleAuthError(
                "Gmail API on nahi hai. Google Cloud (OAuth wala project) > APIs & Services > "
                "Library > 'Gmail API' > Enable karo."
            )
        return GoogleAuthError(f"Google error ({r.status_code}) {what} par.")
    if err == "invalid_grant":
        return GoogleAuthError(
            "Google ne refresh token nahi maana (revoke ho gaya ya purana hai). "
            "Test page par dobara 'Google connect karo' karo."
        )
    if err == "invalid_client":
        return GoogleAuthError(
            "GOOGLE_OAUTH_CLIENT_ID ya GOOGLE_OAUTH_CLIENT_SECRET galat hai. Cloud Run mein check karo."
        )
    if err == "redirect_uri_mismatch":
        return GoogleAuthError(
            "Redirect URI match nahi hua. Test page par dikha URI Google Cloud ke OAuth client mein daalo."
        )
    return GoogleAuthError(f"Google error ({r.status_code}) {what} par.")


class GoogleOAuth:
    """Owner ke Google account ke tokens. Sirf ek account.

    write_enabled=False (default) = sirf read-only scopes maangta hai.
    """

    def __init__(
        self,
        http: httpx.AsyncClient,
        client_id: str,
        client_secret: str,
        refresh_token: str = "",
        clock=time.monotonic,
        write_enabled: bool = False,
    ):
        self._http = http
        self.write_enabled = bool(write_enabled)
        self.client_id = client_id.strip()
        self._client_secret = client_secret.strip()
        self._refresh_token = refresh_token.strip()
        self._clock = clock
        self._lock = asyncio.Lock()
        self._access_token: str | None = None
        self._expires_at = 0.0
        # Pichhli baar Google ne kaunsi permissions batayin (check ke liye).
        self.scopes: set[str] = set()

    @property
    def connected(self) -> bool:
        return bool(self._refresh_token)

    @property
    def required_scopes(self) -> list[str]:
        """Is mode mein connect screen kaunsi permissions maangegi."""
        return scopes_for(self.write_enabled)

    @property
    def has_write_scopes(self) -> bool:
        """Pichhle token mein dono write permissions hain? (flag off = hamesha False)

        self.scopes access_token() ke baad bharta hai. Khaali = abhi pata nahi = False.
        """
        return self.write_enabled and all(s in self.scopes for s in WRITE_SCOPES)

    # ---------- connect (ek baar) ----------
    def auth_url(self, redirect_uri: str, state: str) -> str:
        params = {
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(self.required_scopes),
            # offline = refresh token chahiye; consent = har baar naya refresh token mile
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "false",
            "state": state,
        }
        return f"{AUTH_URL}?{urlencode(params)}"

    async def exchange_code(self, code: str, redirect_uri: str) -> TokenGrant:
        r = await self._http.post(
            TOKEN_URL,
            data={
                "code": code,
                "client_id": self.client_id,
                "client_secret": self._client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        if r.status_code != 200:
            raise _google_error(r, "code badalne")
        body = r.json()
        return TokenGrant(
            access_token=body["access_token"],
            refresh_token=body.get("refresh_token"),
            expires_in=int(body.get("expires_in", 3600)),
            scopes=set(str(body.get("scope", "")).split()),
        )

    async def revoke(self, token: str) -> None:
        """Galat account ka token turant band karo. Fail ho to bhi chalega."""
        try:
            await self._http.post(REVOKE_URL, data={"token": token})
        except httpx.HTTPError:
            pass

    # ---------- roz ka kaam: access token ----------
    async def access_token(self, force: bool = False) -> str:
        """Refresh token se access token. 1 ghante tak cache."""
        if not self.connected:
            raise GoogleAuthError(
                "Google connect nahi hai: Cloud Run mein GOOGLE_REFRESH_TOKEN daalo "
                "(test page par 'Google connect karo' se milta hai)."
            )
        async with self._lock:
            now = self._clock()
            if not force and self._access_token and now < self._expires_at:
                return self._access_token
            try:
                r = await self._http.post(
                    TOKEN_URL,
                    data={
                        "client_id": self.client_id,
                        "client_secret": self._client_secret,
                        "refresh_token": self._refresh_token,
                        "grant_type": "refresh_token",
                    },
                )
            except httpx.HTTPError as exc:
                raise GoogleAuthError("Google tak pahunch nahi paaye. Thodi der baad try karo.") from exc
            if r.status_code != 200:
                raise _google_error(r, "token lene")
            body = r.json()
            expires_in = int(body.get("expires_in", 3600))
            self._access_token = body["access_token"]
            if body.get("scope"):
                self.scopes = set(str(body["scope"]).split())
            self._expires_at = now + max(expires_in - EXPIRY_MARGIN_SECONDS, 0)
            return self._access_token

    async def account_email(self, access_token: str | None = None) -> str:
        """Token kis Gmail account ka hai (Gmail profile se, gmail.readonly kaafi hai)."""
        token = access_token or await self.access_token()
        try:
            r = await self._http.get(
                GMAIL_PROFILE_URL, headers={"Authorization": f"Bearer {token}"}
            )
        except httpx.HTTPError as exc:
            raise GoogleAuthError("Gmail tak pahunch nahi paaye. Thodi der baad try karo.") from exc
        if r.status_code != 200:
            raise _google_error(r, "Gmail profile")
        return str(r.json().get("emailAddress", "")).lower()


async def post_with_retry(
    http: httpx.AsyncClient,
    google: GoogleOAuth,
    url: str,
    *,
    json: dict,
    params: dict | None = None,
) -> httpx.Response:
    """Google ko POST, owner ke access token ke saath.

    401 aaye (token beech mein expire) to ek baar naya token lekar dobara.
    Bas ek retry, loop nahi (Drive client jaisa, PR 20).
    GoogleAuthError (token nahi mila) aur httpx.HTTPError (network) upar jaate hain.
    """
    token = await google.access_token()
    for attempt in range(2):
        r = await http.post(url, json=json, params=params,
                            headers={"Authorization": f"Bearer {token}"})
        if r.status_code != 401 or attempt == 1:
            return r
        token = await google.access_token(force=True)
    return r  # yahan tak nahi aata


def insufficient_scope(r: httpx.Response) -> bool:
    """403 jo permission (scope) na hone se aaya, API band hone se nahi."""
    if r.status_code != 403:
        return False
    text = r.text.lower()
    return "insufficient" in text or "access_token_scope_insufficient" in text
