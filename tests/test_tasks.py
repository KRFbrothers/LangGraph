"""Chat ke /task, /tasks, /done, /note, /notes: bina Gemini call ke."""

import json

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from app.graph.main_graph import build_graph
from app.graph.state import Context
from app.llm.rate_limit import InMemoryDailyCounter
from app.main import create_app
from app.tasks.commands import HELP, MAX_TEXT_CHARS, TaskCommands, command_of
from app.tasks.store import InMemoryTaskStore
from tests.conftest import fake_model

KEY = {"X-API-Key": "test-key"}


@pytest.fixture
def cmds():
    return TaskCommands(InMemoryTaskStore())


def test_command_of():
    assert command_of("/task kuch") == "/task"
    assert command_of("  /TASKS ") == "/tasks"
    assert command_of("/done 3") == "/done"
    assert command_of("/taskx a") is None
    assert command_of("task kuch") is None
    assert command_of("/pdf budget") is None
    assert command_of("") is None


async def test_add_list_done(cmds):
    r = await cmds.handle("/task Ravi ko   invoice bhejna")
    assert "#1 Ravi ko invoice bhejna" in r and "/done 1" in r
    await cmds.handle("/task Bijli ka bill")
    lst = await cmds.handle("/tasks")
    assert "Khule tasks (2)" in lst and "#2 Bijli ka bill" in lst
    assert "poora" in await cmds.handle("/done 1")
    assert "#1" not in await cmds.handle("/tasks")
    assert "pehle se poora" in await cmds.handle("/done #1")
    assert "nahi mila" in await cmds.handle("/done 99")
    assert "number likho" in await cmds.handle("/done abc")


async def test_empty_and_long(cmds):
    assert "kaam bhi likho" in await cmds.handle("/task")
    assert "lamba" in await cmds.handle("/task " + "x" * (MAX_TEXT_CHARS + 1))
    assert "Koi khula task nahi" in await cmds.handle("/tasks")
    assert "Abhi koi note nahi" in await cmds.handle("/notes")
    assert "text bhi likho" in await cmds.handle("/note")


async def test_notes_newest_first(cmds):
    await cmds.handle("/note pehla")
    await cmds.handle("/note doosra")
    out = await cmds.handle("/notes")
    assert out.index("#2 doosra") < out.index("#1 pehla")


async def test_list_is_capped(cmds):
    for i in range(25):
        await cmds.handle(f"/task kaam {i}")
    out = await cmds.handle("/tasks")
    assert "Khule tasks (20+)" in out and "kaam 19" in out and "kaam 20" not in out


async def test_off_and_db_error():
    off = TaskCommands(None, "Tasks band: table nahi")
    assert await off.handle("/task a") == "Tasks band: table nahi"

    class Broken(InMemoryTaskStore):
        async def add_task(self, text):
            raise RuntimeError("db down")

    assert "database error" in await TaskCommands(Broken()).handle("/task a")
    assert await TaskCommands(InMemoryTaskStore()).handle("hello") == HELP


def _graph(store, model):
    return build_graph(
        model, InMemoryDailyCounter(limit=5), checkpointer=InMemorySaver(),
        store=InMemoryStore(), task_commands=TaskCommands(store),
    )


async def test_graph_command_skips_gemini():
    store = InMemoryTaskStore()
    counter = InMemoryDailyCounter(limit=5)
    # fake_model() ke paas koi jawab nahi: Gemini call hua to test fail hoga.
    graph = build_graph(fake_model(), counter, checkpointer=InMemorySaver(),
                        store=InMemoryStore(), task_commands=TaskCommands(store))
    cfg = {"configurable": {"thread_id": "t1"}}
    out = await graph.ainvoke({"messages": [HumanMessage("/task Doodh lana")]}, cfg, context=Context())
    assert "#1 Doodh lana" in out["messages"][-1].content
    assert out["route"] == "command" and out["sources"] == []
    assert counter.used == 0 and store.tasks[1].text == "Doodh lana"


async def test_graph_normal_message_still_chats():
    graph = _graph(InMemoryTaskStore(), fake_model("Namaste"))
    out = await graph.ainvoke({"messages": [HumanMessage("hi")]},
                              {"configurable": {"thread_id": "t2"}}, context=Context())
    assert out["messages"][-1].content == "Namaste"


def test_stream_endpoint_returns_command_reply(settings):
    graph = _graph(InMemoryTaskStore(), fake_model())
    with TestClient(create_app(settings=settings, graph=graph)) as c:
        tid = c.post("/v1/threads", headers=KEY).json()["thread_id"]
        r = c.post(f"/v1/threads/{tid}/runs/stream", headers=KEY, json={"message": "/task Gas booking"})
        tokens = [json.loads(line[6:])["text"] for line in r.text.splitlines()
                  if line.startswith("data: ") and '"text"' in line]
        assert "#1 Gas booking" in "".join(tokens) and "event: done" in r.text
        assert "event: sources" not in r.text


def test_test_page_mentions_commands(settings, make_graph):
    graph, _ = make_graph("x")
    with TestClient(create_app(settings=settings, graph=graph)) as c:
        assert "/task" in c.get("/").text and "/done" in c.get("/").text
