"""Owner ke Gmail aur Calendar ke liye Google login (OAuth), sirf padhne ki permission.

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

Sirf 2 permissions: gmail.readonly aur calendar.readonly. App mail bhej,
delete ya calendar badal nahi sakta.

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
SCOPES = [GMAIL_READONLY, CALENDAR_READONLY]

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


def missing_scopes(granted: set[str]) -> list[str]:
    """Google ki screen par koi box untick kiya ho to wo yahan dikhega."""
    return [s for s in SCOPES if s not in granted]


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
    """Owner ke Google account ke tokens. Sirf ek account, sirf read-only."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        client_id: str,
        client_secret: str,
        refresh_token: str = "",
        clock=time.monotonic,
    ):
        self._http = http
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

    # ---------- connect (ek baar) ----------
    def auth_url(self, redirect_uri: str, state: str) -> str:
        params = {
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(SCOPES),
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
