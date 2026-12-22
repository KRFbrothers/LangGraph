"""Phase 5C: Telegram par /mail aur /event ke Approve/Reject buttons.

Simple shabdon mein:
- Graph /mail ya /event par interrupt() mein rukta hai. Bot preview ke neeche 2 button
  bhejta hai: Approve (callback_data "a:<action_id>") aur Reject ("r:<action_id>").
  Data 22 bytes ka hai, Telegram ki 64 byte seema ke andar.
- Button dabaya = Telegram ek callback_query bhejta hai. Bot sirf owner ka, private
  chat ka click maanta hai, phir wahi decide() chalata hai jo web/test page chalata hai
  (app/approvals/service.py). Google tak jaana ledger ke "approved" se tay hota hai,
  button ke text se nahi.
- Is file mein sirf chhoti cheezein hain: data banana/padhna aur user ko dikhne wale text.
  Asli kaam app/telegram/bot.py mein hai.
"""

from __future__ import annotations

import re

from app.approvals.service import STATUS_TEXT
from app.approvals.store import ApprovalStore

APPROVE_LABEL = "Approve"
REJECT_LABEL = "Reject"
_DATA = re.compile(r"^([ar]):([a-v0-9]{20})$")
_DECISION = {"a": "approve", "r": "reject"}

# Button dabne ke turant baad ka chhota toast (answerCallbackQuery).
TOAST = {
    "approved": "Approve ho gaya. Bana raha hoon...",
    "rejected": "Reject ho gaya. Kuch nahi banega.",
    "expired": "Ye approval expire ho chuka. Kuch nahi bana.",
}
BAD_BUTTON = "Ye button samajh nahi aaya. Command dobara likho."
WRITE_OFF_TOAST = "Write abhi band hai. Kuch nahi bana."
RESULT_LABEL = "Natija: "
RUN_SLOW = (
    "Google se jawab mein der lag rahi hai. Thodi der baad Gmail Drafts ya Calendar dekh lo, "
    "command dobara mat likhna."
)
RUN_ERROR = "Kuch galat ho gaya. Gmail Drafts ya Calendar dekh lo, phir dobara try karo."
WRITE_HELP = (
    "/mail email@pata baat (Gmail draft), /event kal 5 baje kaam (Calendar event).\n"
    "Dono mein pehle preview aata hai. Approve dabaoge tabhi banega."
)


def approval_buttons(action_id: str) -> list[tuple[str, str]]:
    """Preview ke neeche ke 2 button: (label, callback_data)."""
    return [(APPROVE_LABEL, f"a:{action_id}"), (REJECT_LABEL, f"r:{action_id}")]


def parse_callback(data) -> tuple[str, str] | None:
    """'a:<id>' -> ('approve', id). Kuch aur aaye to None (us par kuch nahi hota)."""
    if not isinstance(data, str):
        return None
    m = _DATA.match(data)
    if not m:
        return None
    return _DECISION[m.group(1)], m.group(2)


async def stale_text(store: ApprovalStore, action_id: str, thread_id: str, fallback: str) -> str:
    """decide() ne mana kiya. Ledger dekh kar saaf wajah do (double-tap, expire, naya message)."""
    try:
        row = await store.get(action_id)
    except Exception:  # noqa: BLE001 - toast ke liye DB fail ho to bhi saada jawab do
        return fallback
    if row is None or row.thread_id != thread_id or row.status == "pending":
        return fallback
    status = STATUS_TEXT.get(row.status, row.status)
    if row.status in ("expired", "superseded"):
        return f"Ye approval {status}. Kuch nahi bana. Command dobara likho."
    return f"Pehle hi ho chuka ({status})."
