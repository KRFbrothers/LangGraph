from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.graph.main_graph import build_graph, build_history
from app.graph.state import Context
from app.graph.tools import DOCS_TOOL_NAME, make_docs_tool
from app.llm.rate_limit import InMemoryDailyCounter
from tests.fakes import ScriptedChatModel

CFG = {"configurable": {"thread_id": "t-tools"}}


def tool_call(query, i=1):
    return AIMessage(
        content="", tool_calls=[{"name": DOCS_TOOL_NAME, "args": {"query": query}, "id": f"c{i}"}]
    )


def make(replies, searches, max_rounds=2):
    async def search(q):
        searches.append(q)
        return "[Source 1: report.pdf, page 2, match 0.91]\nTotal budget 5 lakh hai"

    model = ScriptedChatModel(replies=list(replies), seen=[])
    counter = InMemoryDailyCounter(limit=100)
    graph = build_graph(
        model,
        counter,
        checkpointer=InMemorySaver(),
        tools=[make_docs_tool(search)],
        tools_model=model,
        max_tool_rounds=max_rounds,
    )
    return graph, model, counter


async def test_model_searches_pdfs_then_answers_with_source():
    searches = []
    graph, model, counter = make(
        [tool_call("report budget"), AIMessage(content="Budget 5 lakh hai (report.pdf, page 2)")],
        searches,
    )
    out = await graph.ainvoke({"messages": [HumanMessage("report mein budget?")]}, CFG, context=Context())
    assert searches == ["report budget"]
    assert out["messages"][-1].content.endswith("(report.pdf, page 2)")
    assert any(isinstance(m, ToolMessage) and "page 2" in m.content for m in out["messages"])
    assert counter.used == 2  # dono LLM calls gini gayi
    # system prompt mein PDF tool ki hidayat gayi
    assert "search_my_pdfs" in model.seen[0][0].content


async def test_tool_rounds_are_capped():
    searches = []
    graph, model, _ = make(
        [tool_call("a", 1), tool_call("b", 2), AIMessage(content="docs mein nahi mila")],
        searches,
        max_rounds=2,
    )
    out = await graph.ainvoke({"messages": [HumanMessage("kuch?")]}, CFG, context=Context())
    assert searches == ["a", "b"]
    assert out["messages"][-1].content == "docs mein nahi mila"
    # aakhri call bina tools ke: tool results system prompt mein, history mein tool messages nahi
    final_call = model.seen[-1]
    assert "PDF/web search ke results" in final_call[0].content
    assert not any(isinstance(m, ToolMessage) for m in final_call)


async def test_plain_question_needs_no_search():
    searches = []
    graph, _, counter = make([AIMessage(content="Namaste")], searches)
    out = await graph.ainvoke({"messages": [HumanMessage("hi")]}, CFG, context=Context())
    assert searches == [] and out["messages"][-1].content == "Namaste" and counter.used == 1


def test_build_history_drops_old_tool_steps_and_starts_with_human():
    msgs = [
        HumanMessage("pehla"),
        tool_call("x"),
        ToolMessage(content="r", tool_call_id="c1"),
        AIMessage(content="pehla jawab"),
        HumanMessage("doosra"),
        tool_call("y", 2),
        ToolMessage(content="r2", tool_call_id="c2"),
    ]
    hist, tool_text = build_history(msgs, 20)
    assert [type(m).__name__ for m in hist] == [
        "HumanMessage", "AIMessage", "HumanMessage", "AIMessage", "ToolMessage"
    ]
    assert tool_text == ""
    flat, tool_text = build_history(msgs, 20, flatten_current_tools=True)
    assert [m.content for m in flat] == ["pehla", "pehla jawab", "doosra"] and tool_text == "r2"
    short, _ = build_history(msgs, 2)
    assert isinstance(short[0], HumanMessage) and short[0].content == "doosra"


def test_build_history_drops_unanswered_old_questions():
    msgs = [
        HumanMessage("a"),
        AIMessage(content="a ka jawab"),
        HumanMessage("atka 1"),
        HumanMessage("atka 2"),
        HumanMessage("Hi"),
    ]
    hist, _ = build_history(msgs, 20)
    assert [m.content for m in hist] == ["a", "a ka jawab", "Hi"]


def test_stream_api_with_pdf_tool(settings):
    import json

    from fastapi.testclient import TestClient

    from app.main import create_app

    searches = []
    graph, _, _ = make(
        [tool_call("budget"), AIMessage(content="Budget 5 lakh hai (report.pdf, page 2)")], searches
    )
    key = {"X-API-Key": "test-key"}
    with TestClient(create_app(settings=settings, graph=graph)) as c:
        r = c.post("/v1/threads/t5/runs/stream", headers=key, json={"message": "budget?"})
        tokens = [
            json.loads(line[6:])["text"]
            for line in r.text.splitlines()
            if line.startswith("data: ") and '"text"' in line
        ]
        assert "".join(tokens) == "Budget 5 lakh hai (report.pdf, page 2)"
        hist = c.get("/v1/threads/t5/messages", headers=key).json()["messages"]
    # tool-call wala khaali step history mein nahi dikhta
    assert [m["role"] for m in hist] == ["user", "assistant"]
