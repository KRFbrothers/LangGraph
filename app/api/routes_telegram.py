"""Telegram bot ke endpoints.

POST /v1/telegram/webhook -> Telegram yahan har naya message (aur Approve/Reject
                             button ka click, callback_query) bhejta hai.
                             Sirf sahi secret header ke saath (dekho app/telegram/api.py).
GET  /v1/telegram/status  -> test page: bot on hai? webhook juda hai? (owner)
POST /v1/telegram/connect -> test page ka "Telegram jodo" button (owner):
                             webhook set karo, "/" wala command menu set karo,
                             aur owner ID ho to tumhe ek test message bhejo.
"""

from __future__ import annotations

import hmac
import logging

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status

from app.api.deps import get_app_settings, require_owner
from app.api.schemas import TelegramConnectOut, TelegramStatus
from app.config import Settings
from app.telegram.api import TelegramError
from app.telegram.bot import TelegramBot

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/telegram", tags=["telegram"])
WEBHOOK_PATH = "/v1/telegram/webhook"

TELEGRAM_OFF = "Telegram band hai: Cloud Run mein TELEGRAM_BOT_TOKEN daalo (BotFather se)."
OWNER_MISSING = (
    "TELEGRAM_OWNER_ID abhi khaali hai. Bot ko Telegram mein koi bhi message bhejo, "
    "wo tumhara ID batayega. Wahi number Cloud Run mein daalo."
)


def get_bot(request: Request) -> TelegramBot:
    bot = getattr(request.app.state, "telegram", None)
    if bot is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, TELEGRAM_OFF)
    return bot


def webhook_url(request: Request, settings: Settings) -> str:
    if settings.telegram_webhook_url.strip():
        return settings.telegram_webhook_url.strip()
    host = request.url.hostname or ""
    return f"https://{host}{WEBHOOK_PATH}"  # Cloud Run bahar hamesha https


@router.post("/webhook", include_in_schema=False)
async def webhook(
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
) -> dict:
    bot: TelegramBot | None = getattr(request.app.state, "telegram", None)
    given = (x_telegram_bot_api_secret_token or "").encode()
    if bot is None or not hmac.compare_digest(given, bot.secret.encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Galat secret.")
    try:
        update = await request.json()
    except ValueError:
        return {"ok": True}  # tuta hua JSON: Telegram ko dobara bhejne ka faayda nahi
    if not isinstance(update, dict):
        return {"ok": True}
    try:
        result = await bot.handle_update(
            update,
            graph=getattr(request.app.state, "graph", None),
            brief=getattr(request.app.state, "brief", None),
            brief_off_reason=getattr(request.app.state, "brief_disabled_reason", None),
            # Phase 5C: Approve/Reject buttons. None = write band, bot pehle jaisa.
            approvals=getattr(request.app.state, "approvals", None),
        )
    except TelegramError as exc:
        # Jawab bhej nahi paaye. 200 hi lautao, warna Telegram wahi message baar baar bhejega.
        log.warning("Telegram jawab nahi gaya: %s", exc)
        result = "send_failed"
    return {"ok": True, "result": result}


@router.get("/status", response_model=TelegramStatus)
async def telegram_status(
    request: Request,
    _: str = Depends(require_owner),
    settings: Settings = Depends(get_app_settings),
) -> TelegramStatus:
    bot: TelegramBot | None = getattr(request.app.state, "telegram", None)
    expected = webhook_url(request, settings)
    if bot is None:
        return TelegramStatus(enabled=False, reason=TELEGRAM_OFF, webhook_url=expected)
    out = TelegramStatus(
        enabled=True,
        owner_set=bot.owner_id is not None,
        reason=None if bot.owner_id is not None else OWNER_MISSING,
        webhook_url=expected,
        send_brief=bot.can_send_brief,
    )
    try:
        me = await bot.api.get_me()
        info = await bot.api.get_webhook_info()
    except TelegramError as exc:
        out.reason = f"Telegram se baat nahi hui: {exc}"
        return out
    out.bot_username = me.get("username")
    out.webhook_ok = info.get("url") == expected
    out.pending_updates = info.get("pending_update_count")
    out.last_error = info.get("last_error_message")
    return out


@router.post("/connect", response_model=TelegramConnectOut)
async def telegram_connect(
    request: Request,
    _: str = Depends(require_owner),
    settings: Settings = Depends(get_app_settings),
    bot: TelegramBot = Depends(get_bot),
) -> TelegramConnectOut:
    url = webhook_url(request, settings)
    try:
        me = await bot.api.get_me()
        await bot.api.set_webhook(url, bot.secret)
        await bot.api.set_commands()
    except TelegramError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from None
    username = me.get("username")
    if bot.owner_id is None:
        return TelegramConnectOut(
            ok=True, bot_username=username, webhook_url=url, test_message_sent=False,
            note=OWNER_MISSING,
        )
    try:
        await bot.api.send_text(bot.owner_id, "Bot jud gaya. Ab yahin chat karo, ya /help likho.")
        sent, note = True, "Telegram mein test message dekho."
    except TelegramError as exc:
        sent = False
        note = (
            f"Webhook juda, par test message nahi gaya ({exc}). Telegram mein apne bot "
            f"@{username} ko kholo aur Start dabao, phir dobara try karo. "
            "TELEGRAM_OWNER_ID bhi check karo."
        )
    return TelegramConnectOut(
        ok=True, bot_username=username, webhook_url=url, test_message_sent=sent, note=note
    )
