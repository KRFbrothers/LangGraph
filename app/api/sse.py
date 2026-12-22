"""SSE (Server-Sent Events) helper.

SSE ek simple tareeka hai jisme server ek hi HTTP response mein thoda
thoda text bhejta rehta hai. Har event aisa dikhta hai:

    event: token
    data: {"text": "Nam"}

Abhi ke events:
- token:   jawab ka agla tukda, {"text": "..."}
- sources: jawab kin PDFs/links se aaya, {"sources": [{...}, ...]}.
           Sirf tab aata hai jab search hua ho, aur hamesha `done` se
           theek pehle. Duplicate (same PDF page ya same link) hata diye jaate hain.
- approval_required (Phase 5B): /mail ya /event ne graph rok diya, tumhare Approve
           ka intezaar. {"action_id": "<20 akshar>", "kind": "gmail_draft" | "calendar_event",
           "preview": "...", "expires_at": "<ISO UTC>"}. Iske baad `done` aata hai
           {"thread_id": "...", "status": "awaiting_approval"}. Approve/Reject ke liye
           POST /v1/threads/{thread_id}/runs/resume {"action_id": "...", "decision": "approve" | "reject"}.
- error:   kuch galat hua, {"message": "..."}
- done:    run khatam, {"thread_id": "..."}. Resume ke baad
           {"thread_id": "...", "status": "done" | "failed" | "rejected" | "expired" | ...}.
Baad ke phases mein tool_start, tool_end judenge.
"""

import json


def sse_event(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
