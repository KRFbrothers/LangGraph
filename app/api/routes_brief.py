"""Morning brief (Phase 3, PR B).

POST /v1/jobs/morning-brief -> aaj ka brief banao (Cloud Scheduler roz subah,
                               ya test page ka "Abhi banao" button)
GET  /v1/briefs/today       -> aaj ka brief dikhao (test page)

Job endpoint ko do log chala sakte hain:
- owner (X-API-Key ya login token), jaise test page se
- Cloud Scheduler, apne Google OIDC token ke saath (BRIEF_SCHEDULER_SA wala
  service account). Dekho app/brief/scheduler_auth.py.
`force=true` (dobara banao, Gemini ki ek aur call) sirf owner ke liye.

Telegram bot juda ho (aur TELEGRAM_SEND_BRIEF on) to Scheduler wali call par
brief Telegram par bhi jaata hai. Test page ke button par nahi (Telegram mein
/brief likho). Telegram fail ho to bhi job pass (brief DB mein save hai).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status

from app.api.deps import get_app_settings, require_owner
from app.api.schemas import BriefOut, BriefRunOut, BriefToday
from app.auth.owner import AuthError, api_key_ok, verify_jwt
from app.brief.service import BriefError, MorningBrief
from app.config import Settings

router = APIRouter(tags=["brief"])
JOB_PATH = "/v1/jobs/morning-brief"


def get_brief(request: Request) -> MorningBrief:
    brief = getattr(request.app.state, "brief", None)
    if brief is None:
        reason = getattr(request.app.state, "brief_disabled_reason", None) or "Morning brief band hai."
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, reason)
    return brief


def job_audiences(request: Request, settings: Settings) -> list[str]:
    """Scheduler ke token mein 'audience' inmein se ek hona chahiye."""
    if settings.brief_job_audience.strip():
        return [settings.brief_job_audience.strip()]
    host = request.url.hostname or ""
    base = f"https://{host}"  # Cloud Run bahar hamesha https
    return [f"{base}{JOB_PATH}", base]


async def job_caller(
    request: Request,
    x_api_key: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(get_app_settings),
) -> str:
    """'owner' ya 'scheduler'. Dono nahi = 401."""
    if api_key_ok(x_api_key, settings):
        return "owner"
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        try:
            verify_jwt(token, settings)
            return "owner"
        except AuthError:
            pass
        sched = getattr(request.app.state, "scheduler_auth", None)
        if sched is not None and await sched.ok(token, job_audiences(request, settings)):
            return "scheduler"
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Login chahiye.")


def _out(rec) -> BriefOut:
    return BriefOut(
        day=rec.day.isoformat(),
        text=rec.text,
        created_at=rec.created_at.isoformat(),
        mail_count=rec.mail_count,
        event_count=rec.event_count,
        email_mode=rec.email_mode,
        used_llm=rec.used_llm,
    )


@router.post(JOB_PATH, response_model=BriefRunOut)
async def run_morning_brief(
    request: Request,
    force: bool = False,
    caller: str = Depends(job_caller),
    brief: MorningBrief = Depends(get_brief),
) -> BriefRunOut:
    if force and caller != "owner":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "force sirf owner ke liye hai.")
    try:
        rec, cached = await brief.run(force=force)
    except BriefError as exc:
        # 503 par Cloud Scheduler khud dobara try karta hai (retry setting ho to).
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    telegram_sent = None
    bot = getattr(request.app.state, "telegram", None)
    if caller == "scheduler" and bot is not None and bot.can_send_brief:
        telegram_sent = await bot.send_brief(rec.day.isoformat(), rec.text)
    return BriefRunOut(brief=_out(rec), cached=cached, telegram_sent=telegram_sent)


@router.get("/v1/briefs/today", response_model=BriefToday)
async def brief_today(request: Request, _: str = Depends(require_owner)) -> BriefToday:
    brief: MorningBrief | None = getattr(request.app.state, "brief", None)
    if brief is None:
        return BriefToday(
            enabled=False,
            reason=getattr(request.app.state, "brief_disabled_reason", None) or "Morning brief band hai.",
        )
    rec = await brief.get_today()
    return BriefToday(
        enabled=True,
        email_mode=brief.email_mode,
        scheduler_ready=getattr(request.app.state, "scheduler_auth", None) is not None,
        brief=_out(rec) if rec else None,
    )
