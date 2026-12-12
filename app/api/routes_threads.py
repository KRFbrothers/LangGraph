"""Chat ke endpoints.

POST /v1/threads                       -> naya thread (conversation) id
GET  /v1/threads/{id}/messages         -> purane messages
POST /v1/threads/{id}/runs/stream      -> message bhejo, jawab SSE mein aata hai
"""

from __future__ import annotations

import json
import logging
import uuid

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage

from app.api.deps import get_app_settings, get_graph, require_owner
from app.api.schemas import ChatMessage, RunRequest, ThreadCreated, ThreadMessages
from app.api.sse import sse_event
from app.config import Settings
from app.graph.state import Context

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/threads", tags=["threads"])

_ROLE = {"human": "user", "ai": "assistant", "system": "system", "tool": "tool"}


def _text(content) -> str:
    """Gemini kabhi content ko list of parts deta hai, use text banao."""
    if isinstance(content, str):
        return content
    parts = []
    for part in content or []:
        if isinstance(part, str):
            parts.append(part)
        elif isinstance(part, dict) and part.get("type") == "text":
            parts.append(str(part.get("text", "")))
    return "".join(parts)


def dedupe_sources(sources) -> list[dict]:
    """Same PDF ka same page ya same link dobara aaye to ek hi rakho (pehla wala)."""
    out: list[dict] = []
    seen: set = set()
    for src in sources or []:
        if not isinstance(src, dict):
            continue
        if src.get("url"):
            key = ("url", src.get("kind"), src["url"])
        elif src.get("filename") is not None:
            key = ("pdf", src.get("kind"), src["filename"], src.get("page"))
        else:
            key = ("raw", json.dumps(src, sort_keys=True, default=str))
        if key in seen:
            continue
        seen.add(key)
        out.append(src)
    return out


@router.post("", response_model=ThreadCreated)
async def create_thread(_: str = Depends(require_owner)) -> ThreadCreated:
    # Thread tab "banta" hai jab pehla message aata hai; yahan sirf id dete hain.
    return ThreadCreated(thread_id=str(uuid.uuid4()))


@router.get("/{thread_id}/messages", response_model=ThreadMessages)
async def get_messages(
    thread_id: str, _: str = Depends(require_owner), graph=Depends(get_graph)
) -> ThreadMessages:
    snapshot = await graph.aget_state({"configurable": {"thread_id": thread_id}})
    messages = (snapshot.values or {}).get("messages", [])
    return ThreadMessages(
        thread_id=thread_id,
        messages=[
            ChatMessage(role=_ROLE.get(m.type, "assistant"), content=_text(m.content))
            for m in messages
            # Tool-call wale khaali AI messages (PDF search ka andar ka step) mat dikhao.
            if m.type in ("human", "ai") and _text(m.content)
        ],
    )


@router.post("/{thread_id}/runs/stream")
async def run_stream(
    thread_id: str,
    body: RunRequest,
    _: str = Depends(require_owner),
    graph=Depends(get_graph),
    settings: Settings = Depends(get_app_settings),
) -> StreamingResponse:
    # recursion_limit: graph loop mein phase to itne steps par ruk jaaye.
    config = {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": settings.graph_recursion_limit,
    }
    inputs = {"messages": [HumanMessage(content=body.message)], "client": body.client}

    async def events():
        sent_any = False
        try:
            async for chunk in graph.astream(
                inputs,
                config,
                context=Context(),
                stream_mode="messages",
                version="v2",
            ):
                if chunk.get("type") != "messages":
                    continue
                msg, metadata = chunk["data"]
                if metadata.get("langgraph_node") != "chat":
                    continue
                if not isinstance(msg, (AIMessageChunk, AIMessage)):
                    continue
                text = _text(msg.content)
                if text:
                    sent_any = True
                    yield sse_event("token", {"text": text})
            # State ek hi baar padho (ek DB call): sources aur fallback text dono yahin se.
            snapshot = await graph.aget_state(config)
            values = snapshot.values or {}
            if not sent_any:
                # Jaise daily limit wala message: token stream nahi hua, poora bhejo.
                msgs = values.get("messages", [])
                if msgs and msgs[-1].type == "ai":
                    yield sse_event("token", {"text": _text(msgs[-1].content)})
            sources = dedupe_sources(values.get("sources"))
            if sources:
                # Search hua ho tabhi; simple chat par ye event nahi aata.
                yield sse_event("sources", {"sources": sources})
            yield sse_event("done", {"thread_id": thread_id})
        except Exception:  # noqa: BLE001 - user ko saaf error, logs mein detail
            log.exception("run failed for thread %s", thread_id)
            yield sse_event("error", {"message": "Kuch galat ho gaya. Thodi der baad try karo."})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
