"""Telegram se aaye message ka kya karna hai.

Sirf owner (TELEGRAM_OWNER_ID) ka, private chat ka, text message hi agent tak
jaata hai. Baaki sab chupchaap ignore (na jawab, na Gemini call).

Owner ke message:
- /start, /help -> madad ka text (Gemini nahi)
- /brief        -> aaj ka morning brief (bana ho to wahi, warna banta hai)
- /id           -> tumhara Telegram user ID
- baaki sab (/task, /tasks, /done, /note, /notes aur normal chat) -> wahi
  graph jo test page chalata hai. Thread: "telegram-<chat id>", to chat ki
  history Telegram ke liye alag rehti hai.

TELEGRAM_OWNER_ID abhi khaali ho to bot sirf bhejne wale ko uska apna ID
batata hai (setup ke liye), aur kuch nahi karta.

Telegram ek hi message dobara bhej sakta hai (agar jawab late ho). Isliye
pichhle update_id yaad rakhte hain, aur ek waqt mein ek hi message chalta hai.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque

from langchain_core.messages import HumanMessage

from app.api.routes_threads import _text, dedupe_sources
from app.graph.state import Context
from app.telegram.api import TelegramAPI, TelegramError
from app.telegram.format import sources_text

log = logging.getLogger(__name__)

HELP_TEXT = (
    "Main tumhara personal agent hoon. Seedha sawaal likho, ya ye commands:\n"
    "/web sawaal (internet search), /pdf sawaal (tumhari PDFs), /dono sawaal (dono),\n"
    "/task kaam (naya task), /tasks (list), /done number (task poora),\n"
    "/note baat (note save), /notes (pichhle notes),\n"
    "/brief (aaj ka morning brief), /id (tumhara Telegram ID).\n"
    "\"yaad rakho: ...\" likhoge to wo baat yaad rakhunga."
)
ERROR_TEXT = "Kuch galat ho gaya. Thodi der baad try karo."
SLOW_TEXT = "Jawab mein bahut der lag gayi, isliye rok diya. Thodi der baad dobara bhejo."
SLOW_WITH_SOURCES_TEXT = (
    "Jawab likhne mein bahut der lag gayi, isliye rok diya. "
    "Par search mein ye mila, inhe khol kar dekh sakte ho:"
)
# seconds; isse zyada laga to rok do (agla message atka na rahe).
# Telegram webhook ka jawab ~60s mein na mile to wahi update dobara bhejta hai.
# Isliye 50s ke andar hi jawab (ya search ke links) bhej do, duplicate retry na aaye.
ANSWER_TIMEOUT = 50.0
ONLY_TEXT = "Abhi main sirf text message samajhta hoon."
LOCAL_COMMANDS = ("/start", "/help", "/brief", "/id")


def error_text(text: str, exc: BaseException) -> str:
    """Kis message par error aaya aur kis type ka, taaki pata chale kya toota."""
    short = " ".join(text.split())
    if len(short) > 40:
        short = short[:40] + "..."
    return f"\"{short}\" ka jawab nahi bana (error: {type(exc).__name__}). {ERROR_TEXT}"
SEEN_LIMIT = 200


ERROR_WITH_SOURCES_TEXT = (
    "Gemini abhi jawab nahi likh paaya (error: {name}). "
    "Par search mein ye mila, inhe khol kar dekh sakte ho:"
)


def error_reply(text: str, exc: BaseException, sources) -> str:
    """Error aaya. Search ke links mil chuke hon to wahi bhejo, warna saaf error."""
    extra = sources_text(dedupe_sources(sources))
    if extra:
        return f"{ERROR_WITH_SOURCES_TEXT.format(name=type(exc).__name__)}\n\n{extra}"
    return error_text(text, exc)


def slow_reply(sources) -> str:
    """Time khatam. Search ke links mil chuke hon to wahi bhejo, warna saada 'der lagi'."""
    extra = sources_text(dedupe_sources(sources))
    return f"{SLOW_WITH_SOURCES_TEXT}\n\n{extra}" if extra else SLOW_TEXT


def owner_id_of(raw: str) -> int | None:
    """TELEGRAM_OWNER_ID text -> number. Khaali ya galat = None."""
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def normalize_command(text: str) -> str:
    """'/task@MeraBot kaam' -> '/task kaam' (Telegram kabhi bot ka naam jodta hai)."""
    text = text.strip()
    if not text.startswith("/"):
        return text
    first, _, rest = text.partition(" ")
    first = first.split("@", 1)[0].lower()
    return f"{first} {rest.strip()}".strip()


class TelegramBot:
    def __init__(
        self,
        api: TelegramAPI,
        owner_id: int | None,
        secret: str,
        *,
        recursion_limit: int = 12,
        send_brief: bool = True,
        typing_every: float = 4.0,
        answer_timeout: float = ANSWER_TIMEOUT,
    ):
        self.api = api
        self.owner_id = owner_id
        self.secret = secret
        self.recursion_limit = recursion_limit
        self.send_brief_enabled = send_brief
        self._typing_every = typing_every
        self._answer_timeout = answer_timeout
        self._seen: deque[int] = deque(maxlen=SEEN_LIMIT)
        self._lock = asyncio.Lock()

    # --- webhook se aaya update ---

    def _is_new(self, update_id) -> bool:
        if not isinstance(update_id, int):
            return True
        if update_id in self._seen:
            return False
        self._seen.append(update_id)
        return True

    async def handle_update(
        self, update: dict, *, graph=None, brief=None, brief_off_reason: str | None = None
    ) -> str:
        """Ek update sambhalo. Lautata hai kya hua (tests aur logs ke liye)."""
        if not self._is_new(update.get("update_id")):
            return "duplicate"
        msg = update.get("message")
        if not isinstance(msg, dict):
            return "ignored"
        chat = msg.get("chat") or {}
        sender = msg.get("from") or {}
        if chat.get("type") != "private" or not isinstance(sender.get("id"), int):
            return "ignored"
        chat_id = chat.get("id")
        if not isinstance(chat_id, int):
            return "ignored"

        if self.owner_id is None:
            # Setup mode: sirf ID batao, agent tak kuch nahi jaata.
            await self.api.send_text(
                chat_id,
                f"Tumhara Telegram user ID: {sender['id']}\n"
                "Cloud Run mein TELEGRAM_OWNER_ID mein yahi number daalo. "
                "Tab tak main kisi ka message agent tak nahi bhejta.",
            )
            return "setup"
        if sender["id"] != self.owner_id:
            log.info("Telegram: anjaan user ka message ignore kiya")
            return "ignored"

        text = msg.get("text")
        if not isinstance(text, str) or not text.strip():
            await self.api.send_text(chat_id, ONLY_TEXT)
            return "not_text"

        text = normalize_command(text)
        async with self._lock:
            # Graph ke har step ka haal yahan aata hai. Time khatam ho jaaye to
            # isse pata chalta hai kahan atka, aur search ke links mile hon to wo bhejte hain.
            progress: dict = {"steps": [], "sources": None, "started": time.monotonic()}
            try:
                reply = await asyncio.wait_for(
                    self._reply(chat_id, text, graph, brief, brief_off_reason, progress),
                    timeout=self._answer_timeout,
                )
            except asyncio.TimeoutError:
                log.error(
                    "Telegram: update %s ka jawab %ss mein nahi bana. Poore hue steps: %s",
                    update.get("update_id"), self._answer_timeout,
                    ", ".join(progress["steps"]) or "koi nahi",
                )
                reply = slow_reply(progress.get("sources"))
            except Exception as exc:  # noqa: BLE001 - user ko saaf error, logs mein detail
                log.exception(
                    "Telegram: jawab banane mein error (update %s, %s)",
                    update.get("update_id"), type(exc).__name__,
                )
                reply = error_reply(text, exc, progress.get("sources"))
            await self.api.send_text(chat_id, reply)
        return "answered"

    async def _reply(
        self, chat_id: int, text: str, graph, brief, brief_off_reason, progress: dict | None = None
    ) -> str:
        cmd = text.split(None, 1)[0]
        if cmd in ("/start", "/help"):
            return HELP_TEXT
        if cmd == "/id":
            return f"Tumhara Telegram user ID: {chat_id}"
        if cmd == "/brief":
            if brief is None:
                return brief_off_reason or "Morning brief band hai."
            rec, _cached = await self._with_typing(chat_id, brief.run())
            return rec.text
        if graph is None:
            return "Agent abhi ready nahi. Thodi der baad try karo."
        return await self._with_typing(chat_id, self._ask_graph(graph, chat_id, text, progress))

    async def _ask_graph(self, graph, chat_id: int, text: str, progress: dict | None = None) -> str:
        """Graph chalao, step by step (stream), taaki har step ka time log ho.

        progress mein har poora step aur is sawaal ke search sources jaate hain.
        Pichhle sawaal ke sources (jo checkpoint mein pade hain) yahan nahi aate,
        kyunki sirf isi run ke nodes ke updates padhte hain.
        """
        progress = progress if progress is not None else {}
        progress.setdefault("steps", [])
        started = progress.setdefault("started", time.monotonic())
        config = {
            "configurable": {"thread_id": f"telegram-{chat_id}"},
            "recursion_limit": self.recursion_limit,
        }
        values: dict = {}
        async for mode, chunk in graph.astream(
            {"messages": [HumanMessage(content=text)], "client": "telegram"},
            config,
            context=Context(),
            stream_mode=["updates", "values"],
        ):
            if mode == "values":
                values = chunk or {}
                continue
            for node, update in (chunk or {}).items():
                elapsed = time.monotonic() - started
                progress["steps"].append(f"{node} {elapsed:.1f}s")
                log.info("Telegram: step %s poora (%.1fs)", node, elapsed)
                if isinstance(update, dict) and "sources" in update:
                    progress["sources"] = update["sources"]
        msgs = (values or {}).get("messages", [])
        answer = _text(msgs[-1].content) if msgs and msgs[-1].type == "ai" else ""
        answer = answer.strip() or "(khaali jawab)"
        extra = sources_text(dedupe_sources((values or {}).get("sources")))
        return f"{answer}\n\n{extra}" if extra else answer

    async def _with_typing(self, chat_id: int, coro):
        """Kaam chalte waqt Telegram mein 'typing...' dikhao (har kuch second)."""

        async def keep_typing():
            while True:
                await self.api.typing(chat_id)
                await asyncio.sleep(self._typing_every)

        typing_task = asyncio.create_task(keep_typing())
        try:
            return await coro
        finally:
            typing_task.cancel()
            try:
                await typing_task
            except asyncio.CancelledError:
                pass

    # --- morning brief Telegram par ---

    @property
    def can_send_brief(self) -> bool:
        return self.send_brief_enabled and self.owner_id is not None

    async def send_brief(self, day: str, text: str) -> bool:
        """Brief owner ko bhejo. Fail ho to False (brief job phir bhi pass)."""
        if not self.can_send_brief:
            return False
        try:
            await self.api.send_text(self.owner_id, f"**Subah ka brief ({day})**\n\n{text}")
        except TelegramError as exc:
            log.warning("Brief Telegram par nahi gaya: %s", exc)
            return False
        return True
