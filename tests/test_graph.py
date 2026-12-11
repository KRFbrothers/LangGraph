from langchain_core.messages import HumanMessage

from app.graph.state import Context

CFG = {"configurable": {"thread_id": "t1"}}


async def test_chat_replies_and_keeps_history(make_graph):
    graph, _ = make_graph("Pehla jawab", "Doosra jawab")
    await graph.ainvoke({"messages": [HumanMessage("hi")]}, CFG, context=Context())
    out = await graph.ainvoke({"messages": [HumanMessage("aur?")]}, CFG, context=Context())
    texts = [m.content for m in out["messages"]]
    assert texts == ["hi", "Pehla jawab", "aur?", "Doosra jawab"]


async def test_yaad_rakho_saves_fact_and_loads_next_time(make_graph):
    graph, store = make_graph("Theek hai", "Ok")
    await graph.ainvoke(
        {"messages": [HumanMessage("Yaad rakho: meri chai bina cheeni")]}, CFG, context=Context()
    )
    items = store.search(("owner", "owner", "facts"))
    assert [i.value["text"] for i in items] == ["meri chai bina cheeni"]

    out = await graph.ainvoke({"messages": [HumanMessage("kya pata hai?")]}, CFG, context=Context())
    assert out["user_context"]["facts"] == ["meri chai bina cheeni"]


async def test_daily_limit_gives_friendly_message(make_graph):
    graph, _ = make_graph("x", limit=0)
    out = await graph.ainvoke({"messages": [HumanMessage("hi")]}, CFG, context=Context())
    assert "limit" in out["messages"][-1].content
