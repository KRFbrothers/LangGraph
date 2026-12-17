"""Morning brief banana: Gmail + Calendar padho, Gemini se likhwao, DB mein rakho.

Flow (ek din mein):
1. Aaj ka brief DB mein hai aur Gemini se bana tha? Wahi lautao (Gemini call nahi).
2. Gmail (mode ke hisaab se) aur Calendar ek saath padho.
   Ek fail ho to doosre se brief banta hai, aur brief mein wajah likhi hoti hai.
   Dono fail = error (kuch save nahi), taaki Scheduler dobara try kar sake.
3. Gemini ki rozana ginti (`llm` counter) mein 1 lo, ek call se brief likho.
   Limit poori ya Gemini error = bina Gemini wali seedhi list. Aisa brief
   agli request par dobara Gemini se banne ki koshish karta hai.
4. DB mein save, din ke hisaab se.

Phase 3 (PR C): saath mein khule tasks (DB) aur follow-ups (tumhare bheje
mails jinka jawab nahi aaya) bhi padhte hain. Inme se koi fail ho to brief
phir bhi banta hai, bas us section mein wajah likhi hoti hai.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta, tzinfo

from langchain_core.runnables import Runnable

from app.brief.builder import BriefInputs, model_text, plain_brief, prompt_messages
from app.brief.clock import today_in
from app.brief.store import BriefRecord, BriefStore
from app.google.calendar import CalendarError, CalendarReader
from app.google.gmail import GmailError, GmailReader
from app.llm.rate_limit import DailyCounter, DailyLimitReached
from app.tasks.store import TaskStore

log = logging.getLogger(__name__)


class BriefError(Exception):
    """Brief nahi ban paaya. User ko dikhane layak wajah, Hinglish mein."""


class MorningBrief:
    def __init__(
        self,
        gmail: GmailReader,
        calendar: CalendarReader,
        model: Runnable,
        counter: DailyCounter,
        store: BriefStore,
        tz: tzinfo,
        email_mode: str = "none",
        max_mails: int = 20,
        now=None,
        tasks: TaskStore | None = None,
        followup_days: int = 3,
        max_followups: int = 8,
    ):
        self._gmail = gmail
        self._calendar = calendar
        self._model = model
        self._counter = counter
        self.store = store
        self.tz = tz
        self.email_mode = email_mode
        self._max_mails = max_mails
        self._now = now  # tests ke liye
        self._tasks = tasks
        self.followup_days = followup_days
        self._max_followups = max_followups
        # Ek waqt mein ek hi brief bane (Scheduler + button ek saath aayein to bhi).
        self._lock = asyncio.Lock()

    def today(self):
        return today_in(self.tz, self._now() if self._now else None)

    async def get_today(self) -> BriefRecord | None:
        return await self.store.get(self.today())

    async def run(self, force: bool = False) -> tuple[BriefRecord, bool]:
        """(brief, cached). cached=True = DB wala purana brief, Gemini call nahi hua."""
        async with self._lock:
            day = self.today()
            old = await self.store.get(day)
            if old and old.used_llm and not force:
                return old, True

            inp = await self._read(day)
            text, used_llm = await self._write(inp)
            rec = BriefRecord(
                day=day,
                text=text,
                mail_count=len(inp.mails),
                event_count=len(inp.today_events),
                email_mode=self.email_mode,
                used_llm=used_llm,
            )
            await self.store.save(rec)
            log.info("Morning brief bana (%s, gemini=%s, mails=%d, events=%d)",
                     day, used_llm, rec.mail_count, rec.event_count)
            return rec, False

    async def _read(self, day) -> BriefInputs:
        inp = BriefInputs(day=day, email_mode=self.email_mode, followup_days=self.followup_days)
        mails_res, events_res, tasks_res, follow_res = await asyncio.gather(
            self._gmail.recent_unread(self.email_mode, self._max_mails),
            self._calendar.events(day, 2, self.tz),
            self._open_tasks(),
            self._followups(),
            return_exceptions=True,
        )
        if isinstance(tasks_res, BaseException):
            log.error("Brief: tasks padhne mein error", exc_info=tasks_res)
            inp.tasks_error = "database error (Cloud Run logs dekho)."
        else:
            inp.tasks = tasks_res
        if isinstance(follow_res, GmailError):
            inp.followup_error = str(follow_res)
        elif isinstance(follow_res, BaseException):
            log.error("Brief: follow-ups padhne mein error", exc_info=follow_res)
            inp.followup_error = "anjaan error (Cloud Run logs dekho)."
        else:
            inp.followups = follow_res
        if isinstance(mails_res, GmailError):
            inp.gmail_error = str(mails_res)
        elif isinstance(mails_res, BaseException):
            log.exception("Gmail padhne mein error", exc_info=mails_res)
            inp.gmail_error = "anjaan error (Cloud Run logs dekho)."
        else:
            inp.mails = mails_res
        if isinstance(events_res, CalendarError):
            inp.calendar_error = str(events_res)
        elif isinstance(events_res, BaseException):
            log.exception("Calendar padhne mein error", exc_info=events_res)
            inp.calendar_error = "anjaan error (Cloud Run logs dekho)."
        else:
            tomorrow = day + timedelta(days=1)
            inp.today_events = [e for e in events_res if e.day == day]
            inp.tomorrow_events = [e for e in events_res if e.day == tomorrow]

        mails_failed = inp.gmail_error is not None or self.email_mode == "none"
        if inp.calendar_error and mails_failed:
            reason = inp.calendar_error
            if inp.gmail_error and inp.gmail_error != inp.calendar_error:
                reason += f" Gmail: {inp.gmail_error}"
            raise BriefError(f"Brief nahi bana. Calendar: {reason}")
        return inp

    async def _open_tasks(self):
        if self._tasks is None:
            return []
        return await self._tasks.open_tasks(limit=50)

    async def _followups(self):
        # Mails band (none) = bheje mail bhi nahi padhte.
        if self.email_mode == "none" or self.followup_days <= 0:
            return []
        now = self._now() if self._now else None
        return await self._gmail.awaiting_reply(self.followup_days, self._max_followups, now=now)

    async def _write(self, inp: BriefInputs) -> tuple[str, bool]:
        try:
            await self._counter.take()
        except DailyLimitReached:
            return plain_brief(inp, "Aaj ki Gemini limit poori, isliye seedhi list"), False
        try:
            msg = await self._model.ainvoke(prompt_messages(inp))
            text = model_text(msg.content)
        except Exception:  # noqa: BLE001 - Gemini fail ho to bhi brief mile
            log.exception("Brief: Gemini call fail")
            return plain_brief(inp, "Gemini abhi jawab nahi de raha, isliye seedhi list"), False
        if not text:
            return plain_brief(inp, "Gemini ne khaali jawab diya, isliye seedhi list"), False
        return text, True
