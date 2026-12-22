"""Phase 5B: decide() = Approve/Reject ka ek hi darwaza. Web, Android (aur 5C mein Telegram) yahi chalate hain.

decide(graph, thread_id, action_id, decision, via):
1. Graph mein abhi khula interrupt isi action_id ka hai? (purana/galat id = DecideError, 409)
2. Ledger row isi thread ki hai?
3. Atomic claim: pending -> approved/rejected (sirf tab jab expire na hua ho).
   Claim haar gaye (double-tap) = DecideError "Pehle hi ho chuka". Google call 0.
4. 15 min nikal gaye = row expired, graph ko reject se resume (jawab: "expire ho gaya").
5. Jeete to Command(resume=...) lautata hai. Caller (API) use graph par chalata hai.

Ye function owner auth (require_owner) ke BAAD hi chalta hai. Resume ki value graph
mein sirf "aage chalo" ka signal hai; Google tak jaana ledger ke "approved" se tay hota hai.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from langchain_core.messages import AIMessage
from langgraph.types import Command

from app.approvals.store import ApprovalStore, WriteAction
from app.graph.state import Context

log = logging.getLogger(__name__)

NOT_OPEN = "Ye approval ab khula nahi hai (purana ya galat). Command dobara likho."
STATUS_TEXT = {
    "approved": "approve ho chuka",
    "executing": "chal raha hai",
    "done": "ban chuka",
    "failed": "fail ho chuka",
    "rejected": "cancel ho chuka",
    "expired": "expire ho chuka",
    "superseded": "naye message ki wajah se band ho chuka",
}


class DecideError(Exception):
    """Approve/Reject nahi ho saka. message user ko dikhane layak hai."""

    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass
class Decided:
    action: WriteAction
    outcome: str  # approved / rejected / expired
    command: Command


def open_approval(snapshot) -> dict | None:
    """Graph snapshot mein khula write interrupt (action_id wala). Nahi to None."""
    for intr in getattr(snapshot, "interrupts", None) or ():
        value = getattr(intr, "value", None)
        if isinstance(value, dict) and value.get("action_id"):
            return value
    return None


def last_ai_text(values: dict) -> str:
    msgs = (values or {}).get("messages") or []
    if msgs and isinstance(msgs[-1], AIMessage):
        content = msgs[-1].content
        return content if isinstance(content, str) else str(content)
    return ""


class ApprovalService:
    def __init__(self, store: ApprovalStore):
        self.store = store

    async def close_open(self, thread_id: str) -> list[WriteAction]:
        """Naya message aaya: is chat ke pending actions superseded. Purana Approve ab kuch nahi karega.

        Graph ka purana interrupt LangGraph khud chhod deta hai jab naya input aata hai
        (test: tests/test_write_flow.py, new message ke baad interrupt gayab).
        """
        closed = await self.store.close_pending(thread_id)
        if closed:
            log.info("write: %d pending action(s) superseded (thread %s)", len(closed), thread_id)
        return closed

    async def decide(self, graph, thread_id: str, action_id: str, decision: str,
                     via: str) -> Decided:
        if decision not in ("approve", "reject"):
            raise DecideError("decision sirf approve ya reject ho sakta hai.", 422)
        config = {"configurable": {"thread_id": thread_id}}
        snapshot = await graph.aget_state(config)
        open_value = open_approval(snapshot)
        if not open_value or open_value.get("action_id") != action_id:
            raise DecideError(NOT_OPEN)
        row = await self.store.get(action_id)
        if row is None or row.thread_id != thread_id:
            raise DecideError(NOT_OPEN)
        won = await self.store.claim(
            action_id, thread_id, "approved" if decision == "approve" else "rejected", via
        )
        if won is not None:
            log.info("write %s: %s (via %s)", action_id, won.status, via)
            return Decided(won, won.status, Command(resume={"decision": decision}))
        expired = await self.store.expire(action_id, thread_id)
        if expired is not None:
            log.info("write %s: expired", action_id)
            return Decided(expired, "expired", Command(resume={"decision": "reject"}))
        row = await self.store.get(action_id)
        status = row.status if row else "missing"
        raise DecideError(f"Pehle hi ho chuka ({STATUS_TEXT.get(status, status)}).")

    async def run(self, graph, decided: Decided, config: dict) -> tuple[str, str]:
        """Command ko graph par chalao. (jawab ka text, ledger ka aakhri status)."""
        values = await graph.ainvoke(decided.command, config, context=Context())
        row = await self.store.get(decided.action.action_id)
        return last_ai_text(values), (row.status if row else "missing")
