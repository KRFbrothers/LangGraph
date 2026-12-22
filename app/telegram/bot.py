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

Phase 5C (write on ho tab): /mail ya /event par graph ruk jaata hai. Bot preview ke
neeche Approve/Reject buttons bhejta hai. Button ka click (callback_query) sirf owner
ka, private chat ka maana jaata hai, aur wahi decide() chalata hai jo test page chalata
hai. Naya text message aaya to khula approval band (superseded) aur purane buttons hat
jaate hain. Write band ho (approvals=None) to sab pehle jaisa.

Telegram ek hi message dobara bhej sakta hai (agar jawab late ho). Isliye
pichhle update_id yaad rakhte hain, aur ek waqt mein ek hi message chalta hai.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass

from langchain_core.messages import HumanMessage

from app.api.routes_threads import _text, dedupe_sources
from app.approvals.service import DecideError, open_approval
from app.graph.state import Context
from app.telegram.api import TelegramAPI, TelegramError
from app.telegram.approvals import (
    BAD_BUTTON,
    RESULT_LABEL,
    RUN_ERROR,
    RUN_SLOW,
    TOAST,
    WRITE_HELP,
    WRITE_OFF_TOAST,
    approval_buttons,
    parse_callback,
    stale_text,
)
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
NO_PREVIEW = "(preview nahi bana)"
LOCAL_COMMANDS = ("/start", "/help", "/brief", "/id")


def error_text(text: str, exc: BaseException) -> str:
    """Kis message par error aaya aur kis type ka, taaki pata chale kya toota."""
    short = " ".join(text.split())
    if len(short) > 40:
        short = short[:40] + "..."
    return f"\"{short}\" ka jawab nahi bana (error: {type(exc).__name__}). {ERROR_TEXT}"
SEEN_LIMIT = 200


def help_text(writes_on: bool = False) -> str:
    """/help ka text. /mail aur /event sirf tab dikhte hain jab write on ho."""
    return f"{HELP_TEXT}\n{WRITE_HELP}" if writes_on else HELP_TEXT


@dataclass
class ApprovalPrompt:
    """Graph /mail ya /event par ruka hai. value = interrupt ka data (action_id, preview...)."""

    value: dict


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
        self, update: dict, *, graph=None, brief=None, brief_off_reason: str | None = None,
        approvals=None,
    ) -> str:
        """Ek update sambhalo. Lautata hai kya hua (tests aur logs ke liye).

        approvals = Phase 5B ka ApprovalService. None = write band (pehle jaisa bot).
        """
        if not self._is_new(update.get("update_id")):
            return "duplicate"
        callback = update.get("callback_query")
        if isinstance(callback, dict):
            return await self._handle_callback(callback, graph, approvals)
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
            if approvals is not None:
                # Naya message aaya: is chat ka khula /mail ya /event approval ab stale.
                # Ledger mein superseded, aur purane Approve/Reject buttons hata do.
                await self._close_open(approvals, chat_id)
            # Graph ke har step ka haal yahan aata hai. Time khatam ho jaaye to
            # isse pata chalta hai kahan atka, aur search ke links mile hon to wo bhejte hain.
            progress: dict = {"steps": [], "sources": None, "started": time.monotonic()}
            try:
                reply = await asyncio.wait_for(
                    self._reply(chat_id, text, graph, brief, brief_off_reason, progress,
                                writes_on=approvals is not None),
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
            if isinstance(reply, ApprovalPrompt):
                await self._send_approval(chat_id, reply.value, approvals)
                return "awaiting_approval"
            await self.api.send_text(chat_id, reply)
        return "answered"

    async def _reply(
        self, chat_id: int, text: str, graph, brief, brief_off_reason, progress: dict | None = None,
        *, writes_on: bool = False,
    ) -> str | ApprovalPrompt:
        cmd = text.split(None, 1)[0]
        if cmd in ("/start", "/help"):
            return help_text(writes_on)
        if cmd == "/id":
            return f"Tumhara Telegram user ID: {chat_id}"
        if cmd == "/brief":
            if brief is None:
                return brief_off_reason or "Morning brief band hai."
            rec, _cached = await self._with_typing(chat_id, brief.run())
            return rec.text
        if graph is None:
            return "Agent abhi ready nahi. Thodi der baad try karo."
        return await self._with_typing(
            chat_id, self._ask_graph(graph, chat_id, text, progress, writes_on=writes_on)
        )

    async def _ask_graph(
        self, graph, chat_id: int, text: str, progress: dict | None = None,
        *, writes_on: bool = False,
    ) -> str | ApprovalPrompt:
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
        if writes_on:
            # /mail ya /event: graph interrupt() par ruka? To buttons wala preview chahiye.
            approval = open_approval(await graph.aget_state(config))
            if approval is not None:
                return ApprovalPrompt(approval)
        msgs = (values or {}).get("messages", [])
        answer = _text(msgs[-1].content) if msgs and msgs[-1].type == "ai" else ""
        answer = answer.strip() or "(khaali jawab)"
        extra = sources_text(dedupe_sources((values or {}).get("sources")))
        return f"{answer}\n\n{extra}" if extra else answer

    # --- Phase 5C: Approve/Reject buttons ---

    @staticmethod
    def _thread_id(chat_id: int) -> str:
        return f"telegram-{chat_id}"

    async def _send_approval(self, chat_id: int, value: dict, approvals) -> None:
        """Preview + 2 button bhejo, aur message id ledger mein likho (baad mein buttons hatane ko)."""
        action_id = value["action_id"]
        try:
            message_id = await self.api.send_with_buttons(
                chat_id, value.get("preview") or NO_PREVIEW, approval_buttons(action_id)
            )
        except TelegramError:
            # Preview pahuncha hi nahi: row khuli na chhodo (warna naya /mail BUSY milega).
            await self._close_open(approvals, chat_id)
            raise
        if message_id is None:
            return
        try:
            await approvals.store.set_telegram(action_id, chat_id, message_id)
        except Exception:  # noqa: BLE001 - buttons phir bhi kaam karte hain; bas baad mein hatenge nahi
            log.exception("Telegram message id ledger mein nahi likha (action %s)", action_id)

    async def _close_open(self, approvals, chat_id: int) -> None:
        """Is chat ke pending approvals band (superseded) aur unke buttons hatao."""
        try:
            closed = await approvals.close_open(self._thread_id(chat_id))
        except Exception:  # noqa: BLE001 - chat band nahi karna; row khud expire hogi
            log.exception("close_open fail (telegram chat)")
            return
        for row in closed:
            if row.tg_chat_id and row.tg_message_id:
                await self._drop_buttons(row.tg_chat_id, row.tg_message_id)

    async def _answer(self, callback_id, text: str) -> None:
        if not isinstance(callback_id, str):
            return
        try:
            await self.api.answer_callback(callback_id, text)
        except TelegramError as exc:
            log.warning("answerCallbackQuery nahi gaya: %s", exc)

    async def _drop_buttons(self, chat_id, message_id) -> None:
        if not isinstance(chat_id, int) or not isinstance(message_id, int):
            return
        try:
            await self.api.remove_buttons(chat_id, message_id)
        except TelegramError as exc:
            # Aksar "message is not modified" (buttons pehle hi hat chuke). Koi baat nahi.
            log.info("Buttons nahi hate: %s", exc)

    async def _show_result(self, chat_id: int, message_id, original, result: str) -> None:
        """Preview wale message mein hi natija likho. Na ho sake to naya message."""
        if isinstance(message_id, int) and isinstance(original, str) and original.strip():
            try:
                await self.api.edit_text(
                    chat_id, message_id, f"{original.strip()}\n\n{RESULT_LABEL}{result}"
                )
                return
            except TelegramError as exc:
                log.warning("Preview message edit nahi hua, naya bhej rahe: %s", exc)
        await self.api.send_text(chat_id, result)

    async def _handle_callback(self, callback: dict, graph, approvals) -> str:
        """Approve/Reject button ka click.

        Sirf owner ka click, sirf private chat ka message. Anjaan user = chupchaap ignore
        (na toast, na DB, na Google). Phir decide(): wahi checks jo web par (khula interrupt
        isi action ka? ledger row isi chat ki? atomic claim jeeta?). Haar gaye = toast mein
        wajah, Google call 0.
        """
        sender = callback.get("from") or {}
        message = callback.get("message") or {}
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        if self.owner_id is None or sender.get("id") != self.owner_id:
            log.info("Telegram: anjaan user ka button click ignore kiya")
            return "ignored"
        if chat.get("type") != "private" or not isinstance(chat_id, int):
            return "ignored"
        callback_id = callback.get("id")
        message_id = message.get("message_id")
        parsed = parse_callback(callback.get("data"))
        if parsed is None:
            await self._answer(callback_id, BAD_BUTTON)
            return "callback_bad"
        decision, action_id = parsed
        thread_id = self._thread_id(chat_id)
        async with self._lock:
            if approvals is None or graph is None:
                await self._answer(callback_id, WRITE_OFF_TOAST)
                await self._drop_buttons(chat_id, message_id)
                return "callback_off"
            try:
                decided = await approvals.decide(
                    graph, thread_id, action_id, decision, via="telegram"
                )
            except DecideError as exc:
                text = await stale_text(approvals.store, action_id, thread_id, exc.message)
                await self._answer(callback_id, text)
                await self._drop_buttons(chat_id, message_id)
                return "callback_stale"
            # Claim ho gaya (ya expire). Turant toast aur buttons hatao, taaki doosra tap na ho.
            await self._answer(callback_id, TOAST.get(decided.outcome, ""))
            await self._drop_buttons(chat_id, message_id)
            config = {
                "configurable": {"thread_id": thread_id},
                "recursion_limit": self.recursion_limit,
            }
            try:
                # shield: Telegram ka time khatam ho to bhi kaam adhoora na chhoote.
                result, _final = await asyncio.wait_for(
                    asyncio.shield(approvals.run(graph, decided, config)),
                    timeout=self._answer_timeout,
                )
                result = result or "Ho gaya."
            except asyncio.TimeoutError:
                log.error("Telegram: approval %s ka kaam %ss mein poora nahi hua",
                          action_id, self._answer_timeout)
                result = RUN_SLOW
            except Exception:  # noqa: BLE001 - user ko saaf error, logs mein detail
                log.exception("Telegram: approval %s chalane mein error", action_id)
                result = RUN_ERROR
            await self._show_result(chat_id, message_id, message.get("text"), result)
        return f"callback_{decided.outcome}"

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
