"""Phase 1 ka graph: load_context -> chat -> save_memory.

- load_context: Store se owner ke saved facts padhta hai (long-term memory).
- chat: system prompt + facts + last N messages ko Gemini ko bhejta hai.
- save_memory: agar user ne "yaad rakho: ..." likha, to wo line Store mein
  save karta hai. Isme extra LLM call nahi hota (free quota bachta hai).

Model, counter, checkpointer aur store bahar se aate hain, taaki tests
fake model aur in-memory DB ke saath chal sakein.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.runnables import Runnable
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from app.graph.state import AgentState, Context
from app.llm.rate_limit import DailyCounter, DailyLimitReached

MEMORY_PREFIXES = ("yaad rakho:", "remember:")
MAX_FACTS = 50

SYSTEM_PROMPT = (
    "Tum Fareed ke personal assistant ho. Simple Roman Hinglish mein, seedha "
    "aur chhota jawab do. Jo pata nahi, wo saaf bolo: 'mujhe nahi pata'. "
    "Facts banao mat."
)


def _facts_namespace(owner_id: str) -> tuple[str, ...]:
    return ("owner", owner_id, "facts")


def _last_human_text(state: AgentState) -> str:
    for msg in reversed(state.get("messages", [])):
        if isinstance(msg, HumanMessage):
            return msg.content if isinstance(msg.content, str) else str(msg.content)
    return ""


def build_graph(
    model: BaseChatModel | Runnable,
    counter: DailyCounter,
    *,
    checkpointer=None,
    store=None,
    max_history_messages: int = 20,
):
    """Graph compile karke deta hai. Tests isme fake model bhejte hain."""

    async def load_context(state: AgentState, runtime: Runtime[Context]) -> dict:
        facts: list[str] = []
        if runtime.store is not None:
            items = await runtime.store.asearch(
                _facts_namespace(runtime.context.owner_id), limit=MAX_FACTS
            )
            facts = [str(item.value.get("text", "")) for item in items]
        return {"user_context": {"facts": facts}}

    async def chat(state: AgentState, runtime: Runtime[Context]) -> dict:
        try:
            counter.take()
        except DailyLimitReached:
            return {
                "messages": [
                    AIMessage(
                        content="Aaj ki free LLM limit poori ho gayi. Kal phir try karo."
                    )
                ]
            }

        facts = (state.get("user_context") or {}).get("facts") or []
        system_text = SYSTEM_PROMPT
        if facts:
            system_text += "\n\nOwner ke baare mein yaad rakhi baatein:\n" + "\n".join(
                f"- {f}" for f in facts
            )

        # Sirf last N messages bhejo, taaki tokens aur quota bache.
        history = state.get("messages", [])[-max_history_messages:]
        reply = await model.ainvoke([SystemMessage(content=system_text), *history])
        return {"messages": [reply]}

    async def save_memory(state: AgentState, runtime: Runtime[Context]) -> dict:
        text = _last_human_text(state).strip()
        lower = text.lower()
        prefix = next((p for p in MEMORY_PREFIXES if lower.startswith(p)), None)
        if prefix is None or runtime.store is None:
            return {}
        fact = text[len(prefix):].strip()
        if not fact:
            return {}
        await runtime.store.aput(
            _facts_namespace(runtime.context.owner_id),
            str(uuid.uuid4()),
            {"text": fact, "saved_at": datetime.now(timezone.utc).isoformat()},
        )
        return {}

    builder = StateGraph(AgentState, context_schema=Context)
    builder.add_node("load_context", load_context)
    builder.add_node("chat", chat)
    builder.add_node("save_memory", save_memory)
    builder.add_edge(START, "load_context")
    builder.add_edge("load_context", "chat")
    builder.add_edge("chat", "save_memory")
    builder.add_edge("save_memory", END)
    return builder.compile(checkpointer=checkpointer, store=store)
