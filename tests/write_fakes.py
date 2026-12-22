"""Phase 5B tests ke fakes: nakli Gmail/Calendar writers, nakli Google auth, ghadi aur graph banane wala helper.

Internet, Gemini ya Supabase kuch nahi chahiye.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone

from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from app.approvals.service import ApprovalService
from app.approvals.store import InMemoryApprovalStore
from app.google.calendar_write import CreatedEvent
from app.graph.main_graph import build_graph
from app.graph.write_flow import WriteFlow
from app.llm.rate_limit import InMemoryDailyCounter
from tests.conftest import fake_model
from tests.fakes import ScriptedChatModel

TODAY = date(2026, 12, 23)
MAIL = "/mail ravi@example.com ko kal ki meeting ka reminder bhejna hai"
MAIL_JSON = '{"subject": "Kal ki meeting", "body": "Hi Ravi, kal 11 baje ki meeting yaad dila raha hoon."}'
EVENT = "/event kal 5 baje dentist 30 min"
EVENT_JSON = (
    '{"title": "Dentist", "date": "2026-12-24", "time": "17:00", "minutes": 30, '
    '"description": null}'
)


class Clock:
    """Nakli ghadi: advance() se time aage badhao (expiry test)."""

    def __init__(self):
        self.now = datetime(2026, 12, 23, 6, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, minutes: float) -> None:
        self.now += timedelta(minutes=minutes)


class FakeGmail:
    def __init__(self, error: Exception | None = None):
        self.calls: list[tuple[str, str, str]] = []
        self.error = error

    async def create_draft(self, to, subject, body):
        self.calls.append((to, subject, body))
        if self.error:
            raise self.error
        return f"draft{len(self.calls)}"


class FakeCalendar:
    def __init__(self):
        self.calls: list[tuple] = []

    async def create_event(self, event_id, title, start, minutes, description=""):
        self.calls.append((event_id, title, start, minutes, description))
        return CreatedEvent(event_id=event_id)


class FakeAuth:
    """GoogleOAuth ki jagah: sirf write flag aur permission check."""

    def __init__(self, write_enabled=True, scopes_ok=True, error: Exception | None = None):
        self.write_enabled = write_enabled
        self.scopes_ok = scopes_ok
        self.error = error
        self.token_calls = 0

    async def access_token(self, force=False):
        self.token_calls += 1
        if self.error:
            raise self.error
        return "at"

    @property
    def has_write_scopes(self):
        return self.write_enabled and self.scopes_ok


class SlowModel:
    """Kabhi time par jawab nahi deta (timeout test)."""

    def __init__(self):
        self.calls = 0

    async def ainvoke(self, messages):
        self.calls += 1
        await asyncio.sleep(5)
        return AIMessage(content="{}")


class Rig:
    """Ek test ka poora setup: graph, flow, ledger, writers, model, service."""

    def __init__(self, *json_replies: str, chat_replies=("Chat ka jawab",), gmail=None,
                 calendar=None, google=None, model=None, ttl_minutes=15, llm_timeout=25.0,
                 write_on=True, checkpointer=True):
        self.clock = Clock()
        self.store = InMemoryApprovalStore(clock=self.clock)
        self.gmail = gmail or FakeGmail()
        self.calendar = calendar or FakeCalendar()
        self.google = google or FakeAuth()
        self.model = model or ScriptedChatModel(
            replies=[AIMessage(content=r) for r in json_replies], seen=[]
        )
        self.flow = WriteFlow(
            store=self.store, gmail=self.gmail, calendar=self.calendar, google=self.google,
            model=self.model, counter=InMemoryDailyCounter(limit=100), ttl_minutes=ttl_minutes,
            llm_timeout_seconds=llm_timeout, today=lambda: TODAY,
        )
        self.service = ApprovalService(self.store)
        self.graph = build_graph(
            fake_model(*chat_replies),
            InMemoryDailyCounter(limit=100),
            checkpointer=InMemorySaver() if checkpointer else None,
            store=InMemoryStore(),
            write_flow=self.flow if write_on else None,
        )

    @property
    def llm_calls(self) -> int:
        if isinstance(self.model, ScriptedChatModel):
            return len(self.model.seen)
        return self.model.calls

    @property
    def google_calls(self) -> int:
        return len(self.gmail.calls) + len(self.calendar.calls)
