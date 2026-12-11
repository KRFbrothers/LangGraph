"""SSE (Server-Sent Events) helper.

SSE ek simple tareeka hai jisme server ek hi HTTP response mein thoda
thoda text bhejta rehta hai. Har event aisa dikhta hai:

    event: token
    data: {"text": "Nam"}

Phase 1 mein sirf 3 events: token, error, done.
Baad ke phases mein tool_start, tool_end, approval_required judenge.
"""

import json


def sse_event(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
