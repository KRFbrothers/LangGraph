"""Google connect (Phase 3, PR A): owner ka Gmail + Calendar.

GOOGLE_WRITE_ENABLED=false (default) = sirf padhne ki 2 permissions (aaj jaisa).
true (Phase 5) = 4 permissions: upar ki 2 + Gmail draft + Calendar event.

GET  /v1/google/status   -> connect hai ya nahi, aur Google Cloud mein daalne wala redirect URI
POST /v1/google/connect  -> Google ki permission wali screen ka link (test page wahan bhejta hai)
GET  /v1/google/callback -> Google yahan wapas bhejta hai; refresh token EK BAAR dikhta hai
POST /v1/google/check    -> Cloud Run mein token daalne ke baad: kaam kar raha hai ya nahi

Callback par API key nahi hoti (browser Google se seedha aata hai). Isliye wahan
"state" check hota hai: wo sirf /connect (owner-only) se banta hai aur 10 minute chalta hai.
Phir bhi token tabhi dikhega jab Google account ka email == OWNER_EMAIL ho.
"""

from __future__ import annotations

import html
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse

from app.api.deps import get_app_settings, require_owner
from app.api.schemas import GoogleCheck, GoogleConnectStart, GoogleStatus
from app.config import Settings
from app.google.oauth import (
    READ_SCOPES,
    GoogleAuthError,
    GoogleOAuth,
    check_state,
    make_state,
    missing_scopes,
)

router = APIRouter(prefix="/v1/google", tags=["google"])
log = logging.getLogger(__name__)

CALLBACK_PATH = "/v1/google/callback"
# Token wale page ko browser cache na kare, aur kisi aur site ko link se pata na chale.
PAGE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def get_google(request: Request) -> GoogleOAuth:
    google = getattr(request.app.state, "google", None)
    if google is None:
        reason = getattr(request.app.state, "google_disabled_reason", None) or "Google connect band hai."
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, reason)
    return google


def redirect_uri(request: Request, settings: Settings) -> str:
    """Google ko wapas kahan bhejna hai. Google Cloud mein bhi yahi URI daalna hota hai.

    Cloud Run andar http dikhata hai par bahar https hai, isliye localhost ke
    alawa hamesha https. GOOGLE_OAUTH_REDIRECT_URL se khud bhi set kar sakte ho.
    """
    if settings.google_oauth_redirect_url.strip():
        return settings.google_oauth_redirect_url.strip()
    host = request.url.hostname or ""
    scheme = "http" if host in {"localhost", "127.0.0.1"} else "https"
    port = request.url.port
    netloc = host if port in (None, 80, 443) or scheme == "https" else f"{host}:{port}"
    return f"{scheme}://{netloc}{CALLBACK_PATH}"


def _page(title: str, body_html: str, code: int = 200) -> HTMLResponse:
    doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>{html.escape(title)}</title>
<style>
 body {{ font-family: system-ui, sans-serif; max-width: 640px; margin: 0 auto; padding: 16px; }}
 textarea {{ width: 100%; height: 7em; font-family: monospace; }}
 .warn {{ color: #b00020; }}
</style></head>
<body><h2>{html.escape(title)}</h2>{body_html}<p><a href="/">Test page par wapas</a></p></body></html>"""
    return HTMLResponse(doc, status_code=code, headers=PAGE_HEADERS)


def _fail(msg: str, code: int = 400) -> HTMLResponse:
    return _page("Google connect nahi hua", f'<p class="warn">{html.escape(msg)}</p>', code)


@router.get("/status", response_model=GoogleStatus)
async def google_status(
    request: Request,
    _: str = Depends(require_owner),
    settings: Settings = Depends(get_app_settings),
) -> GoogleStatus:
    google = getattr(request.app.state, "google", None)
    return GoogleStatus(
        enabled=google is not None,
        connected=bool(google and google.connected),
        reason=None if google else getattr(request.app.state, "google_disabled_reason", None),
        redirect_uri=redirect_uri(request, settings),
    )


@router.post("/connect", response_model=GoogleConnectStart)
async def google_connect(
    request: Request,
    _: str = Depends(require_owner),
    settings: Settings = Depends(get_app_settings),
    google: GoogleOAuth = Depends(get_google),
) -> GoogleConnectStart:
    state = make_state(settings.jwt_secret.get_secret_value())
    return GoogleConnectStart(auth_url=google.auth_url(redirect_uri(request, settings), state))


@router.get("/callback", include_in_schema=False)
async def google_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    settings: Settings = Depends(get_app_settings),
) -> HTMLResponse:
    google = getattr(request.app.state, "google", None)
    if google is None:
        return _fail(getattr(request.app.state, "google_disabled_reason", None) or "Google connect band hai.", 503)
    try:
        check_state(state, settings.jwt_secret.get_secret_value())
    except GoogleAuthError as exc:
        return _fail(str(exc))
    if error:
        if error == "access_denied":
            return _fail("Tumne Google par Allow nahi dabaya, isliye kuch nahi bana. Chaho to dobara try karo.")
        return _fail("Google ne login poora nahi kiya. Test page se dobara try karo.")
    if not code:
        return _fail("Google se code nahi aaya. Test page se dobara try karo.")

    try:
        grant = await google.exchange_code(code, redirect_uri(request, settings))
    except GoogleAuthError as exc:
        return _fail(str(exc))

    missing = missing_scopes(grant.scopes, google.required_scopes)
    if missing:
        await google.revoke(grant.refresh_token or grant.access_token)
        if google.write_enabled:
            return _fail(
                "Google ki screen par chaaron box (Gmail padhna, Gmail draft banana, Calendar dekhna, "
                "Calendar event banana) tick karne the. Dobara 'Google connect karo' dabao aur "
                "chaaron tick karo."
            )
        return _fail(
            "Google ki screen par dono box (Gmail padhna aur Calendar dekhna) tick karne the. "
            "Dobara 'Google connect karo' dabao aur dono tick karo."
        )
    try:
        email = await google.account_email(grant.access_token)
    except GoogleAuthError as exc:
        await google.revoke(grant.refresh_token or grant.access_token)
        return _fail(str(exc))
    if email != settings.owner_email.lower():
        await google.revoke(grant.refresh_token or grant.access_token)
        log.warning("Google connect: owner ke alawa kisi aur account se try hua")
        return _fail(
            "Ye Google account OWNER_EMAIL wala nahi hai. Usi account se login karke dobara try karo.", 403
        )
    if not grant.refresh_token:
        return _fail("Google ne refresh token nahi diya. Test page se dobara try karo.")

    token = html.escape(grant.refresh_token)
    body = f"""
<p>Google connect ho gaya ({html.escape(email)}). Ab ye token Cloud Run mein daalna hai.</p>
<p class="warn"><b>Ye token sirf abhi dikh raha hai.</b> App ise kahin save nahi karta.
Ise kisi ko mat bhejna, chat mein bhi nahi. Jiske paas ye ho, wo tumhare mail padh sakta hai.</p>
<textarea readonly onclick="this.select()">{token}</textarea>
<ol>
 <li>Upar ke box par click karo, poora token copy karo.</li>
 <li>Google Cloud > Cloud Run > apni service > Edit &amp; deploy new revision >
     Variables &amp; Secrets: naam <b>GOOGLE_REFRESH_TOKEN</b>, value = ye token. Deploy dabao.</li>
 <li>Deploy ke baad test page par "Google check karo" dabao.</li>
 <li>Phir is tab ko band kar do.</li>
</ol>"""
    return _page("Google connect ho gaya", body)


@router.post("/check", response_model=GoogleCheck)
async def google_check(
    _: str = Depends(require_owner),
    settings: Settings = Depends(get_app_settings),
    google: GoogleOAuth = Depends(get_google),
) -> GoogleCheck:
    try:
        email = await google.account_email()
    except GoogleAuthError as exc:
        return GoogleCheck(ok=False, reason=str(exc))
    if email != settings.owner_email.lower():
        return GoogleCheck(ok=False, reason="Token OWNER_EMAIL wale account ka nahi hai. Dobara connect karo.")
    if google.scopes and missing_scopes(google.scopes, READ_SCOPES):
        return GoogleCheck(
            ok=False,
            reason="Token mein Gmail aur Calendar dono ki permission nahi hai. Dobara connect karo.",
        )
    if not google.write_enabled:
        return GoogleCheck(ok=True, email=email)
    # Flag on: padhna theek hai, ab write permissions alag se batao. Purana
    # read-only token bhi padhne ke liye chalta rehta hai (ok=True).
    if google.has_write_scopes:
        return GoogleCheck(ok=True, email=email, write_ok=True)
    return GoogleCheck(
        ok=True,
        email=email,
        write_ok=False,
        reason=(
            "Padhna theek hai, par token mein Gmail draft aur Calendar event ki permission nahi hai. "
            "Test page par dobara 'Google connect karo', chaaron box tick karo, naya token Cloud Run mein daalo."
        ),
    )
