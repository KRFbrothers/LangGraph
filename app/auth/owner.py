"""Owner-only login.

Do raaste hain:
1. X-API-Key header (OWNER_API_KEY). Scripts aur Phase 1 web page ke liye.
2. Google Sign-In: app Google se id_token laata hai, hum use verify karte
   hain, email == OWNER_EMAIL ho to apna JWT dete hain. Android app aur
   baad ka web UI isi se login karega.
"""

from __future__ import annotations

import hmac
from datetime import datetime, timedelta, timezone

import jwt
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token

from app.config import Settings

JWT_ALGORITHM = "HS256"


class AuthError(Exception):
    pass


def api_key_ok(given: str | None, settings: Settings) -> bool:
    # Aage/peeche ke space/newline hata do (console mein paste karte waqt aa jaate hain).
    given = (given or "").strip()
    expected = settings.owner_api_key.get_secret_value().strip()
    if not given or not expected:
        return False
    # compare_digest: timing attack se bachne ke liye
    return hmac.compare_digest(given.encode(), expected.encode())


def verify_google_token(token: str, settings: Settings) -> str:
    """Google id_token check karo, owner ka email lautao."""
    if not settings.google_client_id:
        raise AuthError("Google login band hai (GOOGLE_CLIENT_ID khaali).")
    try:
        info = google_id_token.verify_oauth2_token(
            token, google_requests.Request(), audience=settings.google_client_id
        )
    except ValueError as exc:  # galat ya expired token
        raise AuthError("Google token sahi nahi hai.") from exc
    email = str(info.get("email", "")).lower()
    if not info.get("email_verified") or email != settings.owner_email.lower():
        raise AuthError("Ye account owner ka nahi hai.")
    return email


def issue_jwt(email: str, settings: Settings) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": email,
        "iat": now,
        "exp": now + timedelta(minutes=settings.jwt_ttl_minutes),
    }
    return jwt.encode(payload, settings.jwt_secret.get_secret_value(), JWT_ALGORITHM)


def verify_jwt(token: str, settings: Settings) -> str:
    try:
        payload = jwt.decode(
            token, settings.jwt_secret.get_secret_value(), algorithms=[JWT_ALGORITHM]
        )
    except jwt.PyJWTError as exc:
        raise AuthError("Token sahi nahi hai ya expire ho gaya.") from exc
    if str(payload.get("sub", "")).lower() != settings.owner_email.lower():
        raise AuthError("Token owner ka nahi hai.")
    return payload["sub"]
