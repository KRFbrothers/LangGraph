import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.auth.owner import issue_jwt
from app.main import create_app

KEY = {"X-API-Key": "test-key"}


@pytest.fixture
def client(settings, make_graph):
    graph, _ = make_graph("Namaste Fareed")
    with TestClient(create_app(settings=settings, graph=graph)) as c:
        yield c


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_index_page(client):
    r = client.get("/")
    assert r.status_code == 200 and "Personal Agent" in r.text


def test_auth_required(client):
    assert client.post("/v1/threads").status_code == 401
    assert client.post("/v1/threads", headers={"X-API-Key": "galat"}).status_code == 401


def test_jwt_works(client, settings):
    token = issue_jwt("owner@example.com", settings)
    r = client.post("/v1/threads", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200


def test_stream_and_history(client):
    tid = client.post("/v1/threads", headers=KEY).json()["thread_id"]
    r = client.post(f"/v1/threads/{tid}/runs/stream", headers=KEY, json={"message": "hi"})
    assert r.status_code == 200
    assert "event: token" in r.text and "event: done" in r.text
    tokens = [
        line[6:] for line in r.text.splitlines() if line.startswith("data: ") and '"text"' in line
    ]
    assert "".join(__import__("json").loads(t)["text"] for t in tokens) == "Namaste Fareed"

    hist = client.get(f"/v1/threads/{tid}/messages", headers=KEY).json()["messages"]
    assert [m["role"] for m in hist] == ["user", "assistant"]
    assert hist[1]["content"] == "Namaste Fareed"


def test_google_login_off_without_client_id(client):
    r = client.post("/v1/auth/google", json={"id_token": "x"})
    assert r.status_code == 401


def test_google_login_runs_token_check_off_event_loop(client, monkeypatch):
    """Google token check (sync network call) thread mein chale, event loop par nahi."""
    import asyncio

    from app.api import routes_auth

    seen = {}

    def fake_verify(token, settings):
        try:
            asyncio.get_running_loop()
            seen["on_loop"] = True
        except RuntimeError:  # thread mein koi loop nahi chal raha: sahi
            seen["on_loop"] = False
        return "owner@example.com"

    monkeypatch.setattr(routes_auth, "verify_google_token", fake_verify)
    r = client.post("/v1/auth/google", json={"id_token": "x"})
    assert r.status_code == 200 and r.json()["access_token"]
    assert seen == {"on_loop": False}


def test_stream_when_daily_limit_reached(settings, make_graph):
    graph, _ = make_graph("x", limit=0)
    with TestClient(create_app(settings=settings, graph=graph)) as c:
        r = c.post("/v1/threads/t9/runs/stream", headers=KEY, json={"message": "hi"})
    assert "limit" in r.text and "event: done" in r.text


def test_api_key_ignores_stray_whitespace(settings, make_graph):
    # Cloud Run console mein value ke aage/peeche space ya newline aa jaye to bhi chale.
    s = settings.model_copy(update={"owner_api_key": SecretStr(" test-key\n")})
    graph, _ = make_graph("ok")
    with TestClient(create_app(settings=s, graph=graph)) as c:
        assert c.post("/v1/threads", headers={"X-API-Key": "test-key"}).status_code == 200
        assert c.post("/v1/threads", headers={"X-API-Key": "test-ke"}).status_code == 401


# ---------- recursion_limit aur sources event ----------
class SpyGraph:
    """Asli graph ke aage ek jasoos: dekhta hai ki kaunsa config gaya."""

    def __init__(self, inner):
        self.inner = inner
        self.stream_configs: list[dict] = []
        self.state_calls = 0

    def astream(self, inputs, config, **kwargs):
        self.stream_configs.append(config)
        return self.inner.astream(inputs, config, **kwargs)

    async def aget_state(self, config):
        self.state_calls += 1
        return await self.inner.aget_state(config)


def sse_events(text: str) -> list[tuple[str, dict]]:
    import json

    out = []
    for block in text.strip().split("\n\n"):
        lines = block.splitlines()
        name = lines[0].removeprefix("event: ")
        out.append((name, json.loads(lines[1].removeprefix("data: "))))
    return out


def research_graph(answer: str, web):
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver

    from app.graph.main_graph import build_graph
    from app.graph.research import Researcher
    from app.llm.rate_limit import InMemoryDailyCounter
    from tests.fakes import ScriptedChatModel

    model = ScriptedChatModel(replies=[AIMessage(content=answer)], seen=[])
    return build_graph(
        model, InMemoryDailyCounter(limit=100), checkpointer=InMemorySaver(),
        researcher=Researcher(None, web),
    )


def test_stream_passes_recursion_limit(settings, make_graph):
    s = settings.model_copy(update={"graph_recursion_limit": 7})
    graph, _ = make_graph("ok")
    spy = SpyGraph(graph)
    with TestClient(create_app(settings=s, graph=spy)) as c:
        r = c.post("/v1/threads/t-rl/runs/stream", headers=KEY, json={"message": "hi"})
    assert "event: done" in r.text
    assert spy.stream_configs[0]["recursion_limit"] == 7
    assert spy.stream_configs[0]["configurable"] == {"thread_id": "t-rl"}


def test_default_recursion_limit_is_12(settings):
    assert settings.graph_recursion_limit == 12


def test_simple_chat_has_no_sources_event(settings, make_graph):
    graph, _ = make_graph("Namaste")
    spy = SpyGraph(graph)
    with TestClient(create_app(settings=settings, graph=spy)) as c:
        r = c.post("/v1/threads/t-plain/runs/stream", headers=KEY, json={"message": "hi"})
    assert "event: sources" not in r.text and "event: done" in r.text
    assert spy.state_calls == 1  # state sirf ek baar padha gaya


def test_limit_reached_reads_state_once(settings, make_graph):
    graph, _ = make_graph("x", limit=0)
    spy = SpyGraph(graph)
    with TestClient(create_app(settings=settings, graph=spy)) as c:
        r = c.post("/v1/threads/t-lim/runs/stream", headers=KEY, json={"message": "hi"})
    assert "limit" in r.text and spy.state_calls == 1  # double DB call nahi


def test_sources_event_deduped_and_before_done(settings):
    from app.web.search import WebHit
    from tests.fakes import FakeWeb

    class DupWeb(FakeWeb):
        async def search(self, query, *, news=False):
            hit = WebHit(title="Example news", url="https://example.com/news", text="t", score=0.8)
            other = WebHit(title="Other", url="https://example.com/other", text="t", score=0.5)
            return [hit, hit, other]

    graph = research_graph("Jawab (source: https://example.com/news)", DupWeb())
    with TestClient(create_app(settings=settings, graph=graph, web_enabled=True)) as c:
        r = c.post("/v1/threads/t-src/runs/stream", headers=KEY, json={"message": "/web langgraph"})
    events = sse_events(r.text)
    names = [n for n, _ in events]
    assert names[-2:] == ["sources", "done"]
    sources = events[-2][1]["sources"]
    assert [s["url"] for s in sources] == ["https://example.com/news", "https://example.com/other"]


def test_dedupe_sources_pdf_and_web():
    from app.api.routes_threads import dedupe_sources

    got = dedupe_sources([
        {"kind": "pdf", "filename": "a.pdf", "page": 2, "score": 0.9},
        {"kind": "pdf", "filename": "a.pdf", "page": 2, "score": 0.7},
        {"kind": "pdf", "filename": "a.pdf", "page": 3, "score": 0.6},
        {"kind": "web", "title": "x", "url": "https://e.com"},
        {"kind": "web", "title": "x again", "url": "https://e.com"},
        "not a dict",
    ])
    assert [(s.get("page"), s.get("url")) for s in got] == [(2, None), (3, None), (None, "https://e.com")]
    assert got[0]["score"] == 0.9  # pehla (behtar) wala bacha
    assert dedupe_sources(None) == []
