"""Telegram Bot API ke saath baat (httpx se, koi nayi library nahi).

Dhyaan: bot token URL ke andar jaata hai (https://api.telegram.org/bot<TOKEN>/...).
Isliye:
- kabhi URL log nahi karte (main.py mein httpx ka INFO log band hai)
- error mein sirf Telegram ki `description` aati hai, aur usme bhi token ho
  to hata dete hain
"""

from __future__ import annotations

import hashlib
import hmac
import logging

import httpx

from app.telegram.format import split_text, to_html

log = logging.getLogger(__name__)

API_BASE = "https://api.telegram.org"

# Telegram mein "/" dabane par jo menu dikhta hai.
BOT_COMMANDS = [
    ("web", "Internet par search: /web sawaal"),
    ("pdf", "Meri PDFs mein search: /pdf sawaal"),
    ("dono", "PDF aur web dono: /dono sawaal"),
    ("task", "Naya task: /task kaam"),
    ("tasks", "Khule tasks ki list"),
    ("done", "Task poora: /done number"),
    ("note", "Note save: /note baat"),
    ("notes", "Pichhle notes"),
    ("brief", "Aaj ka morning brief"),
    ("help", "Kya kya kar sakta hoon"),
]


class TelegramError(Exception):
    """Telegram ne mana kiya ya pahunch nahi paaye. Message mein token kabhi nahi."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def webhook_secret(token: str) -> str:
    """Token se bana secret (64 hex akshar). Alag env var ki zaroorat nahi.

    Telegram har webhook call mein ise X-Telegram-Bot-Api-Secret-Token header
    mein bhejta hai. Hum check karte hain, taaki koi aur nakli message na bhej sake.
    """
    return hmac.new(token.encode(), b"langgraph-telegram-webhook", hashlib.sha256).hexdigest()


class TelegramAPI:
    def __init__(self, token: str, http_client: httpx.AsyncClient, base_url: str = API_BASE):
        self._token = token
        self._http = http_client
        self._base = base_url.rstrip("/")

    def _clean(self, text: str) -> str:
        return text.replace(self._token, "<token>") if self._token else text

    async def call(self, method: str, payload: dict | None = None) -> object:
        url = f"{self._base}/bot{self._token}/{method}"
        try:
            resp = await self._http.post(url, json=payload or {}, timeout=30)
        except httpx.HTTPError as exc:
            # `from None`: andar ki exception mein URL (token) ho sakta hai, log mein na jaaye.
            raise TelegramError(
                f"Telegram tak nahi pahunch paaye ({type(exc).__name__})."
            ) from None
        try:
            body = resp.json()
        except ValueError:
            body = {}
        if resp.status_code != 200 or not body.get("ok"):
            desc = self._clean(str(body.get("description") or f"HTTP {resp.status_code}"))
            raise TelegramError(f"Telegram: {desc}", status=resp.status_code)
        return body.get("result")

    # --- chhote helpers ---

    async def get_me(self) -> dict:
        return await self.call("getMe")  # type: ignore[return-value]

    async def get_webhook_info(self) -> dict:
        return await self.call("getWebhookInfo")  # type: ignore[return-value]

    async def set_webhook(self, url: str, secret: str) -> None:
        await self.call(
            "setWebhook",
            {
                "url": url,
                "secret_token": secret,
                # callback_query = Approve/Reject button ka click (Phase 5C).
                "allowed_updates": ["message", "callback_query"],
                # Ek waqt mein ek hi update (Cloud Run par 1 instance, Gemini quota bachta hai).
                "max_connections": 1,
                "drop_pending_updates": True,
            },
        )

    async def set_commands(self) -> None:
        await self.call(
            "setMyCommands",
            {"commands": [{"command": c, "description": d} for c, d in BOT_COMMANDS]},
        )

    async def typing(self, chat_id: int) -> None:
        try:
            await self.call("sendChatAction", {"chat_id": chat_id, "action": "typing"})
        except TelegramError:
            pass  # "typing..." na dikhe to koi baat nahi

    async def _send_chunk(self, chat_id: int, chunk: str, extra: dict | None = None) -> object:
        """Ek tukda bhejo. HTML na chale (400) to wahi tukda saada text."""
        extra = extra or {}
        try:
            return await self.call(
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": to_html(chunk),
                    "parse_mode": "HTML",
                    "link_preview_options": {"is_disabled": True},
                    **extra,
                },
            )
        except TelegramError as exc:
            if exc.status != 400:
                raise
            log.warning("Telegram HTML nahi samjha, saada text bhej rahe: %s", exc)
            return await self.call(
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": chunk,
                    "link_preview_options": {"is_disabled": True},
                    **extra,
                },
            )

    async def send_text(self, chat_id: int, text: str) -> None:
        """Lamba text tukdon mein bhejo. HTML na chale to wahi tukda saada text."""
        for chunk in split_text(text) or ["(khaali jawab)"]:
            await self._send_chunk(chat_id, chunk)

    async def send_with_buttons(
        self, chat_id: int, text: str, buttons: list[tuple[str, str]]
    ) -> int | None:
        """Text bhejo, aakhri tukde ke neeche ek line mein buttons (label, callback_data).

        Lautata hai aakhri message ka id (isi ke buttons baad mein hatate hain).
        """
        chunks = split_text(text) or ["(khaali jawab)"]
        for chunk in chunks[:-1]:
            await self._send_chunk(chat_id, chunk)
        markup = {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in buttons]]}
        result = await self._send_chunk(chat_id, chunks[-1], {"reply_markup": markup})
        message_id = result.get("message_id") if isinstance(result, dict) else None
        return message_id if isinstance(message_id, int) else None

    async def answer_callback(self, callback_id: str, text: str = "") -> None:
        """Button dabne ka jawab (chhota toast). Ye na bhejo to button par spinner ghoomta rehta hai."""
        payload: dict = {"callback_query_id": callback_id}
        if text:
            payload["text"] = text[:200]  # Telegram ki seema 200 akshar
        await self.call("answerCallbackQuery", payload)

    async def remove_buttons(self, chat_id: int, message_id: int) -> None:
        """Message ke neeche ke buttons hatao (text waisa hi rehta hai)."""
        await self.call(
            "editMessageReplyMarkup",
            {"chat_id": chat_id, "message_id": message_id,
             "reply_markup": {"inline_keyboard": []}},
        )

    async def edit_text(self, chat_id: int, message_id: int, text: str) -> None:
        """Purane message ka text badlo (buttons ke bina). HTML na chale to saada text."""
        base = {"chat_id": chat_id, "message_id": message_id,
                "reply_markup": {"inline_keyboard": []},
                "link_preview_options": {"is_disabled": True}}
        try:
            await self.call("editMessageText",
                            {**base, "text": to_html(text), "parse_mode": "HTML"})
        except TelegramError as exc:
            if exc.status != 400:
                raise
            await self.call("editMessageText", {**base, "text": text})
