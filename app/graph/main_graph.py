"""Graph: load_context -> chat -> (tools -> chat)* -> save_memory.

- load_context: Store se owner ke saved facts padhta hai (long-term memory).
- chat: system prompt + facts + last N messages ko Gemini ko bhejta hai.
- tools (Phase 2): agar model ne PDF search maanga, to search chala ke
  result wapas chat ko deta hai. Ek sawaal par max `max_tool_rounds` baar,
  taaki loop mein free quota na khaaye.
- save_memory: agar user ne "yaad rakho: ..." likha, to wo line Store mein
  save karta hai. Isme extra LLM call nahi hota (free quota bachta hai).

Model, counter, checkpointer aur store bahar se aate hain, taaki tests
fake model aur in-memory DB ke saath chal sakein. `tools` na diye jaayein
to graph bilkul Phase 1 jaisa hai.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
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

DOCS_PROMPT = (
    "\n\nFareed ki upload ki hui PDFs search karne ke liye `search_my_pdfs` tool hai. "
    "Jab sawaal uski files, reports, PDFs ya documents ke baare mein ho, pehle ye "
    "tool chalao. PDF se jo bhi baat batao, uske saath source likho, jaise "
    "(report.pdf, page 3). Tool ke result mein jawab na mile to saaf bolo: "
    "'docs mein nahi mila'. Andaza laga kar number ya fact mat banao."
)


def _facts_namespace(owner_id: str) -> tuple[str, ...]:
    return ("owner", owner_id, "facts")


def _last_human_text(state: AgentState) -> str:
    for msg in reversed(state.get("messages", [])):
        if isinstance(msg, HumanMessage):
            return msg.content if isinstance(msg.content, str) else str(msg.content)
    return ""


def _has_text(msg: AnyMessage) -> bool:
    content = msg.content
    if isinstance(content, str):
        return bool(content.strip())
    return any(
        (isinstance(p, str) and p.strip()) or (isinstance(p, dict) and p.get("text"))
        for p in content or []
    )


def build_history(
    messages: list[AnyMessage], max_messages: int, *, flatten_current_tools: bool = False
) -> tuple[list[AnyMessage], str]:
    """Model ko bhejne wali history, aur (zaroorat ho to) tool results ka text.

    - Purane turns se sirf user ke sawaal aur assistant ke text jawab jaate hain
      (purane tool calls/results nahi), taaki tokens bache aur Gemini ko adhoore
      tool messages na milein.
    - Abhi wale sawaal ke tool messages waise hi jaate hain. Agar
      flatten_current_tools=True (tool rounds khatam), to unka text alag
      lautaate hain, jo system prompt mein judta hai.
    - Last N messages, par shuruaat hamesha user ke message se.
    """
    last_human = max(
        (i for i, m in enumerate(messages) if isinstance(m, HumanMessage)), default=None
    )
    if last_human is None:
        return [], ""
    earlier = [
        m
        for m in messages[:last_human]
        if isinstance(m, HumanMessage)
        or (isinstance(m, AIMessage) and not m.tool_calls and _has_text(m))
    ]
    current = list(messages[last_human:])
    tool_text = ""
    if flatten_current_tools:
        tool_text = "\n\n".join(
            str(m.content) for m in current if isinstance(m, ToolMessage)
        )
        current = [current[0]]
    history = (earlier + current)[-max(max_messages, len(current)):]
    while history and not isinstance(history[0], HumanMessage):
        history.pop(0)
    return history, tool_text


def _tool_rounds_since_last_human(messages: list[AnyMessage]) -> int:
    rounds = 0
    for msg in reversed(messages):
        if isinstance(msg, HumanMessage):
            break
        if isinstance(msg, AIMessage) and msg.tool_calls:
            rounds += 1
    return rounds


def build_graph(
    model: BaseChatModel | Runnable,
    counter: DailyCounter,
    *,
    checkpointer=None,
    store=None,
    max_history_messages: int = 20,
    tools: list[BaseTool] | None = None,
    tools_model: BaseChatModel | Runnable | None = None,
    max_tool_rounds: int = 2,
):
    """Graph compile karke deta hai. Tests isme fake model bhejte hain.

    tools_model = wahi model jisme tools "bind" kiye gaye hon (Gemini ko
    tools ki list pata ho). Tools ho par tools_model na ho to error.
    """
    tools = list(tools or [])
    if tools and tools_model is None:
        raise ValueError("tools diye hain to tools_model bhi chahiye")
    tools_by_name = {t.name: t for t in tools}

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
        system_text = SYSTEM_PROMPT + (DOCS_PROMPT if tools else "")
        if facts:
            system_text += "\n\nOwner ke baare mein yaad rakhi baatein:\n" + "\n".join(
                f"- {f}" for f in facts
            )

        all_messages = state.get("messages", [])
        use_tools = bool(tools) and _tool_rounds_since_last_human(all_messages) < max_tool_rounds
        # Sirf last N messages bhejo, taaki tokens aur quota bache.
        history, tool_text = build_history(
            all_messages, max_history_messages, flatten_current_tools=not use_tools
        )
        if tool_text:
            system_text += (
                "\n\nIs sawaal ke liye PDF search ke results (ab aur search nahi hoga, "
                "inhi se jawab do):\n" + tool_text
            )
        llm = tools_model if use_tools else model
        reply = await llm.ainvoke([SystemMessage(content=system_text), *history])
        return {"messages": [reply]}

    async def run_tools(state: AgentState) -> dict:
        last = state["messages"][-1]
        results = []
        for call in last.tool_calls:
            tool = tools_by_name.get(call["name"])
            if tool is None:
                content = f"'{call['name']}' naam ka tool nahi hai."
            else:
                try:
                    content = str(await tool.ainvoke(call["args"]))
                except Exception as exc:  # noqa: BLE001 - model ko saaf batao, graph mat todo
                    content = f"Tool fail hua: {type(exc).__name__}"
            results.append(ToolMessage(content=content, tool_call_id=call["id"], name=call["name"]))
        return {"messages": results}

    def after_chat(state: AgentState) -> str:
        last = state["messages"][-1]
        if tools and isinstance(last, AIMessage) and last.tool_calls:
            return "tools"
        return "save_memory"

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
    if tools:
        builder.add_node("tools", run_tools)
        builder.add_conditional_edges("chat", after_chat, ["tools", "save_memory"])
        builder.add_edge("tools", "chat")
    else:
        builder.add_edge("chat", "save_memory")
    builder.add_edge("save_memory", END)
    return builder.compile(checkpointer=checkpointer, store=store)
