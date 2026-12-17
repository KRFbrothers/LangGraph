"""Nakli Gmail + Calendar (FakeGoogle ke upar), aur nakli Gemini. Internet nahi."""

from __future__ import annotations

from datetime import datetime, timezone

import httpx
from langchain_core.messages import AIMessage

from app.brief.clock import IST
from app.brief.service import MorningBrief
from app.brief.store import InMemoryBriefStore
from app.google.calendar import CalendarReader
from app.google.gmail import GmailReader
from app.llm.rate_limit import InMemoryDailyCounter
from tests.google_fakes import FakeGoogle

# 17 Dec 2026, raat 8:30 UTC = 18 Dec 2:00 AM IST. "Aaj" = 18 Dec (IST).
NOW = datetime(2026, 12, 17, 20, 30, tzinfo=timezone.utc)


def mail(i, sender, subject, snippet=""):
    return {"id": f"m{i}", "snippet": snippet, "payload": {"headers": [
        {"name": "From", "value": sender}, {"name": "Subject", "value": subject}]}}


DEFAULT_MAILS = [
    mail(1, "Ravi Kumar <ravi@example.com>", "Invoice pending hai", "Bhai invoice kal tak bhej do please"),
    mail(2, "bank@example.com", "Statement ready", "Your statement is ready"),
]
DEFAULT_EVENTS = [
    # UTC mein diye: 04:30 UTC = 10:00 AM IST
    {"summary": "Team call", "start": {"dateTime": "2026-12-18T04:30:00Z"},
     "end": {"dateTime": "2026-12-18T05:30:00Z"}},
    {"summary": "Dentist", "start": {"dateTime": "2026-12-18T10:45:00+05:30"},
     "end": {"dateTime": "2026-12-18T11:15:00+05:30"}},
    {"summary": "Purani meeting", "status": "cancelled",
     "start": {"dateTime": "2026-12-18T12:00:00+05:30"}, "end": {"dateTime": "2026-12-18T13:00:00+05:30"}},
    {"summary": "Holiday", "start": {"date": "2026-12-18"}, "end": {"date": "2026-12-19"}},
    {"summary": "Kal ki standup", "start": {"dateTime": "2026-12-19T09:30:00+05:30"},
     "end": {"dateTime": "2026-12-19T09:45:00+05:30"}},
]


def ms(dt: datetime) -> str:
    """Gmail ka internalDate: epoch milliseconds, string mein."""
    return str(int(dt.timestamp() * 1000))


def tmsg(frm, to, subject, when: datetime, labels=("SENT",)):
    """Thread ke andar ka ek message (metadata format)."""
    return {"labelIds": list(labels), "internalDate": ms(when), "payload": {"headers": [
        {"name": "From", "value": frm}, {"name": "To", "value": to},
        {"name": "Subject", "value": subject}]}}


class FakeWorkspace(FakeGoogle):
    """FakeGoogle + Gmail messages + Calendar events (+ bheje mails ke threads)."""

    def __init__(self, mails=None, events=None, threads=None):
        super().__init__()
        self.threads: dict[str, list[dict]] = dict(threads or {})  # thread id -> messages
        self.mails = list(DEFAULT_MAILS if mails is None else mails)
        self.events = list(DEFAULT_EVENTS if events is None else events)
        self.gmail_status = 200
        self.gmail_body: dict | None = None
        self.calendar_status = 200
        self.calendar_body: dict | None = None
        self.requests: list[httpx.Request] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if url.startswith("https://gmail.googleapis.com/gmail/v1/users/me/threads/"):
            self.requests.append(req)
            if self.gmail_status != 200:
                return httpx.Response(self.gmail_status, json=self.gmail_body or {"error": {"message": "x"}})
            tid = req.url.path.rsplit("/", 1)[-1]
            return httpx.Response(200, json={"id": tid, "messages": self.threads[tid]})
        if url.startswith("https://gmail.googleapis.com/gmail/v1/users/me/messages"):
            self.requests.append(req)
            if self.gmail_status != 200:
                return httpx.Response(self.gmail_status, json=self.gmail_body or {"error": {"message": "x"}})
            path = req.url.path
            if path.endswith("/messages"):
                if "in:sent" in req.url.params.get("q", ""):
                    # Har thread ka ek bheja message (asli Gmail mein ek thread ke kai ho sakte hain).
                    return httpx.Response(200, json={"messages": [
                        {"id": f"s-{t}", "threadId": t} for t in self.threads]})
                return httpx.Response(200, json={"messages": [{"id": m["id"]} for m in self.mails]})
            msg_id = path.rsplit("/", 1)[-1]
            return httpx.Response(200, json=next(m for m in self.mails if m["id"] == msg_id))
        if url.startswith("https://www.googleapis.com/calendar/v3/"):
            self.requests.append(req)
            if self.calendar_status != 200:
                return httpx.Response(self.calendar_status, json=self.calendar_body or {"error": {"message": "x"}})
            return httpx.Response(200, json={"items": self.events})
        return super().handler(req)


class RecordingModel:
    """Nakli Gemini: jo bhi poocho, wahi jawab. Har call yaad rakhta hai."""

    def __init__(self, reply="**Aaj ka calendar**\n- 10:00 AM Team call", fail=False):
        self.reply = reply
        self.fail = fail
        self.calls: list[list] = []

    async def ainvoke(self, messages):
        self.calls.append(messages)
        if self.fail:
            raise RuntimeError("429 quota")
        return AIMessage(content=self.reply)


def make_brief(ws: FakeWorkspace | None = None, *, mode="subject", model=None,
               limit=10, store=None, now=NOW, tasks=None, followup_days=3):
    ws = ws or FakeWorkspace()
    google, http = ws.oauth("rt-owner")
    model = model or RecordingModel()
    counter = InMemoryDailyCounter(limit=limit)
    brief = MorningBrief(
        GmailReader(http, google), CalendarReader(http, google), model, counter,
        store or InMemoryBriefStore(), IST, email_mode=mode, now=lambda: now,
        tasks=tasks, followup_days=followup_days,
    )
    return brief, ws, model, counter
