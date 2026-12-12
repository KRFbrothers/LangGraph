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
- error:   kuch galat hua, {"message": "..."}
- done:    run khatam, {"thread_id": "..."}
Baad ke phases mein tool_start, tool_end, approval_required judenge.
"""

import json


def sse_event(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
