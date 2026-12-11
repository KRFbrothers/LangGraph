"""POST /v1/auth/google: Google id_token do, apna JWT lo."""

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import get_app_settings
from app.api.schemas import GoogleLoginRequest, TokenResponse
from app.auth.owner import AuthError, issue_jwt, verify_google_token
from app.config import Settings

router = APIRouter(prefix="/v1/auth", tags=["auth"])


@router.post("/google", response_model=TokenResponse)
async def google_login(
    body: GoogleLoginRequest, settings: Settings = Depends(get_app_settings)
) -> TokenResponse:
    try:
        email = verify_google_token(body.id_token, settings)
    except AuthError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc
    return TokenResponse(
        access_token=issue_jwt(email, settings),
        expires_in_minutes=settings.jwt_ttl_minutes,
    )
