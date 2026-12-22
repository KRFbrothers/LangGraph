"""FastAPI dependencies: settings, graph aur owner check."""

from fastapi import Depends, Header, HTTPException, Request, status

from app.auth.owner import AuthError, api_key_ok, verify_jwt
from app.config import Settings


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_graph(request: Request):
    graph = getattr(request.app.state, "graph", None)
    if graph is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Agent abhi ready nahi.")
    return graph


def get_approvals(request: Request):
    """Phase 5B: Approve/Reject service. None = write band (flag off ya table nahi bani)."""
    return getattr(request.app.state, "approvals", None)


def get_thread_store(request: Request):
    """Phase 6A: thread list. None sirf tab jab app state mein kuch na ho (tests mein bhi hota hai)."""
    return getattr(request.app.state, "thread_store", None)


def get_docs(request: Request):
    docs = getattr(request.app.state, "docs", None)
    if docs is None:
        reason = getattr(request.app.state, "docs_disabled_reason", None) or "PDF feature band hai."
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, reason)
    return docs


def get_drive_sync(request: Request):
    sync = getattr(request.app.state, "drive_sync", None)
    if sync is None:
        reason = getattr(request.app.state, "drive_disabled_reason", None) or "Drive sync band hai."
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, reason)
    return sync


def require_owner(
    x_api_key: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(get_app_settings),
) -> str:
    """X-API-Key ya 'Authorization: Bearer <jwt>' mein se koi ek chahiye."""
    if api_key_ok(x_api_key, settings):
        return settings.owner_email
    if authorization and authorization.lower().startswith("bearer "):
        try:
            return verify_jwt(authorization[7:].strip(), settings)
        except AuthError:
            pass
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Login chahiye.")
