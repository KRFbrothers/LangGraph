"""Chat ke endpoints.

POST /v1/threads                       -> naya thread (conversation) id
GET  /v1/threads?limit=30              -> Phase 6A: threads ki list (naya pehle), sidebar ke liye
GET  /v1/threads/{id}/messages         -> purane messages
POST /v1/threads/{id}/runs/stream      -> message bhejo, jawab SSE mein aata hai
POST /v1/threads/{id}/runs/resume      -> Phase 5B: /mail ya /event ka Approve/Reject, jawab SSE mein

/mail ya /event par graph ruk jaata hai: stream mein `approval_required` event aata hai
(preview ke saath), phir `done` {"status": "awaiting_approval"}. Approve tab tak kuch nahi
karta jab tak ledger (write_actions) ka atomic claim na jeete (dekho app/approvals/service.py).
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage

from app.api.deps import (
    get_app_settings,
    get_approvals,
    get_graph,
    get_thread_store,
    require_owner,
)
from app.api.schemas import (
    ChatMessage,
    ResumeRequest,
    RunRequest,
    ThreadCreated,
    ThreadList,
    ThreadMessages,
    ThreadSummary,
)
from app.api.sse import sse_event
from app.approvals.service import DecideError, open_approval
from app.config import Settings
from app.graph.state import Context
from app.threads.store import make_title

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


@router.get("", response_model=ThreadList)
async def list_threads(
    limit: int = Query(default=30, ge=1, le=100),
    _: str = Depends(require_owner),
    thread_store=Depends(get_thread_store),
) -> ThreadList:
    """Phase 6A: Web/Android sidebar. Sirf chhoti `threads` table padhta hai, checkpoints nahi."""
    if thread_store is None:
        return ThreadList(threads=[])
    try:
        rows = await thread_store.list_recent(limit)
    except Exception as exc:  # noqa: BLE001 - user ko saaf error, logs mein detail
        log.exception("thread list fail")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Thread list abhi nahi mil payi. Thodi der baad try karo."
        ) from exc
    return ThreadList(
        threads=[
            ThreadSummary(
                thread_id=r.thread_id,
                title=r.title,
                client=r.client,
                created_at=r.created_at,
                updated_at=r.updated_at,
            )
            for r in rows
        ]
    )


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
    approvals=Depends(get_approvals),
    thread_store=Depends(get_thread_store),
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
            if thread_store is not None:
                # Phase 6A: sidebar list. Naya thread = title pehle message se;
                # purana = sirf updated_at. DB error par chat nahi rukni chahiye.
                try:
                    await thread_store.touch(
                        thread_id, title=make_title(body.message), client=body.client
                    )
                except Exception:  # noqa: BLE001 - list ki wajah se chat band nahi karna
                    log.warning("thread list touch fail (thread %s)", thread_id, exc_info=True)
            if approvals is not None:
                # Naya message aaya: is chat ka koi khula /mail ya /event approval ab stale.
                # Usse pehle band karo, taaki purana Approve button kuch na kar sake.
                try:
                    await approvals.close_open(thread_id)
                except Exception:  # noqa: BLE001 - chat band nahi karna; row khud expire hogi
                    log.exception("close_open fail (thread %s)", thread_id)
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
            approval = open_approval(snapshot)
            if approval is not None:
                # /mail ya /event: graph ruka hai, tumhare Approve/Reject ka intezaar.
                yield sse_event("approval_required", {
                    "action_id": approval["action_id"],
                    "kind": approval.get("kind"),
                    "preview": approval.get("preview", ""),
                    "expires_at": approval.get("expires_at"),
                })
                yield sse_event("done", {"thread_id": thread_id, "status": "awaiting_approval"})
                return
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


@router.post("/{thread_id}/runs/resume")
async def run_resume(
    thread_id: str,
    body: ResumeRequest,
    _: str = Depends(require_owner),
    graph=Depends(get_graph),
    settings: Settings = Depends(get_app_settings),
    approvals=Depends(get_approvals),
) -> StreamingResponse:
    """Approve ya Reject. Galat, purana ya pehle se decide hua action = 409 (Google call 0)."""
    if approvals is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Write band hai.")
    try:
        decided = await approvals.decide(
            graph, thread_id, body.action_id, body.decision, via=body.client
        )
    except DecideError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc
    config = {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": settings.graph_recursion_limit,
    }
    # Claim ho chuka hai, ab graph ko poora chalao (response shuru hone se pehle).
    # shield: browser beech mein band ho jaaye to bhi kaam adhoora na rahe.
    error = None
    text, final = "", decided.outcome
    try:
        text, final = await asyncio.shield(approvals.run(graph, decided, config))
    except Exception:  # noqa: BLE001 - user ko saaf error, logs mein detail
        log.exception("resume failed for thread %s", thread_id)
        error = "Kuch galat ho gaya. Gmail Drafts ya Calendar dekh lo, phir dobara try karo."

    async def events():
        if error:
            yield sse_event("error", {"message": error})
            return
        if text:
            yield sse_event("token", {"text": text})
        yield sse_event("done", {"thread_id": thread_id, "status": final})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
