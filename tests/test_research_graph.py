"""Router + research wala graph, fake model/PDF/web ke saath."""

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.graph.main_graph import build_graph
from app.graph.research import Researcher
from app.graph.state import Context
from app.graph.tools import WEB_TOOL_NAME, make_docs_tool, make_web_tool
from app.llm.rate_limit import InMemoryDailyCounter
from app.rag.service import DocService
from tests.fakes import FakeEmbedder, FakeWeb, MemoryDocRepo, MemoryStorage, ScriptedChatModel, make_pdf

CFG = {"configurable": {"thread_id": "t-research"}}


async def docs_with_report():
    svc = DocService(MemoryDocRepo(), MemoryStorage(), FakeEmbedder())
    await svc.upload("report.pdf", make_pdf(["Intro aur team", "Total budget 5 lakh rupaye hai"]))
    return svc


async def make(replies, *, docs=True, web=None):
    svc = await docs_with_report() if docs else None
    web = web if web is not None else FakeWeb()
    researcher = Researcher(svc, web)
    tools = []
    if researcher.docs_on:
        tools.append(make_docs_tool(researcher.search_pdfs))
    if researcher.web_on:
        tools.append(make_web_tool(researcher.search_web))
    model = ScriptedChatModel(replies=list(replies), seen=[])
    counter = InMemoryDailyCounter(limit=100)
    graph = build_graph(
        model, counter, checkpointer=InMemorySaver(), tools=tools, tools_model=model,
        researcher=researcher,
    )
    return graph, model, counter, web


def system_of(call) -> str:
    assert isinstance(call[0], SystemMessage)
    return call[0].content


async def test_pdf_route_searches_first_with_one_llm_call():
    graph, model, counter, web = await make([AIMessage(content="Budget 5 lakh hai (report.pdf, page 2)")])
    out = await graph.ainvoke({"messages": [HumanMessage("meri pdf mein budget kitna hai?")]}, CFG, context=Context())
    assert out["route"] == "pdf"
    assert counter.used == 1  # router + search mein Gemini call nahi
    sys = system_of(model.seen[0])
    assert "report.pdf, page 2" in sys and "docs mein nahi mila" in sys
    assert "Web search ke results" not in sys and web.queries == []
    assert {"kind": "pdf", "filename": "report.pdf", "page": 2} in [
        {k: s[k] for k in ("kind", "filename", "page")} for s in out["sources"]
    ]


async def test_web_route_uses_command_free_query():
    graph, model, _, web = await make([AIMessage(content="Naya version (source: https://example.com/news)")])
    out = await graph.ainvoke({"messages": [HumanMessage("/web LangGraph version")]}, CFG, context=Context())
    assert out["route"] == "web" and web.queries == ["LangGraph version"]
    assert out["sources"] == [{"kind": "web", "title": "Example news", "url": "https://example.com/news"}]
    assert "https://example.com/news" in system_of(model.seen[0])


async def test_both_route_combines_pdf_and_web():
    graph, model, counter, web = await make([AIMessage(content="dono")])
    out = await graph.ainvoke(
        {"messages": [HumanMessage("meri pdf ka budget aur web par latest khabar")]}, CFG, context=Context()
    )
    assert out["route"] == "both" and counter.used == 1 and len(web.queries) == 1
    sys = system_of(model.seen[0])
    assert "PDF search ke results" in sys and "Web search ke results" in sys
    assert {s["kind"] for s in out["sources"]} == {"pdf", "web"}


async def test_sources_reset_each_turn_and_chat_route_skips_tools():
    graph, model, counter, web = await make([AIMessage(content="a"), AIMessage(content="Namaste")])
    await graph.ainvoke({"messages": [HumanMessage("/web x")]}, CFG, context=Context())
    out = await graph.ainvoke({"messages": [HumanMessage("namaste")]}, CFG, context=Context())
    assert out["route"] == "chat" and out["sources"] == []
    assert "search_web" not in system_of(model.seen[-1])  # chat par tools ki hidayat nahi


async def test_web_failure_is_explained_not_crash():
    graph, model, _, _ = await make([AIMessage(content="web par nahi mila")], web=FakeWeb(fail=True))
    out = await graph.ainvoke({"messages": [HumanMessage("/web x")]}, CFG, context=Context())
    assert out["messages"][-1].content == "web par nahi mila"
    assert "free limit" in system_of(model.seen[0]) and out["sources"] == []


async def test_pdf_route_when_docs_off_gives_reason():
    graph, model, _, _ = await make([AIMessage(content="PDF band hai")], docs=False)
    out = await graph.ainvoke({"messages": [HumanMessage("meri pdf mein budget?")]}, CFG, context=Context())
    assert out["route"] == "pdf" and "PDF search nahi hua" in system_of(model.seen[0])


async def test_auto_route_lets_model_pick_web_tool_and_keeps_sources():
    call = AIMessage(content="", tool_calls=[{"name": WEB_TOOL_NAME, "args": {"query": "langgraph"}, "id": "w1"}])
    graph, model, counter, web = await make([call, AIMessage(content="LangGraph ek library hai (source: https://example.com/news)")])
    out = await graph.ainvoke({"messages": [HumanMessage("LangGraph kya hai")]}, CFG, context=Context())
    assert out["route"] == "auto" and web.queries == ["langgraph"] and counter.used == 2
    assert "search_web" in system_of(model.seen[0]) and "search_my_pdfs" in system_of(model.seen[0])
    assert out["sources"][0]["url"] == "https://example.com/news"


async def test_news_question_asks_web_for_news():
    graph, _, _, web = await make([AIMessage(content="a"), AIMessage(content="b")], docs=False)
    await graph.ainvoke({"messages": [HumanMessage("/web aaj india ki khabar")]}, CFG, context=Context())
    await graph.ainvoke({"messages": [HumanMessage("/web langgraph version")]}, CFG, context=Context())
    assert web.news_flags == [True, False]
