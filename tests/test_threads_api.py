"""Phase 6A: GET /v1/threads list + threads index (fake store, DB nahi)."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.threads.store import InMemoryThreadStore, make_title

KEY = {"X-API-Key": "test-key"}


class FakeClock:
    """Har call par 1 second aage, taaki updated_at ka order pakka ho."""

    def __init__(self):
        self.t = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        self.t += timedelta(seconds=1)
        return self.t


class BrokenStore:
    """DB down jaisa: har call error."""

    async def touch(self, thread_id, *, title, client):
        raise RuntimeError("db down")

    async def list_recent(self, limit=30):
        raise RuntimeError("db down")


def _send(c, tid, message, client="web"):
    r = c.post(f"/v1/threads/{tid}/runs/stream", headers=KEY, json={"message": message, "client": client})
    assert r.status_code == 200 and "event: done" in r.text
    return r


@pytest.fixture
def store():
    return InMemoryThreadStore(clock=FakeClock())


@pytest.fixture
def client(settings, make_graph, store):
    graph, _ = make_graph("a", "b", "c", "d")
    with TestClient(create_app(settings=settings, graph=graph, thread_store=store)) as c:
        yield c


def test_list_requires_auth(client):
    assert client.get("/v1/threads").status_code == 401
    assert client.get("/v1/threads", headers={"X-API-Key": "galat"}).status_code == 401


def test_list_empty(client):
    r = client.get("/v1/threads", headers=KEY)
    assert r.status_code == 200 and r.json() == {"threads": []}


def test_list_newest_updated_first(client):
    _send(client, "t-old", "pehla chat")
    _send(client, "t-new", "doosra chat", client="android")
    _send(client, "t-old", "pehle chat mein phir se")  # ab t-old sabse naya
    threads = client.get("/v1/threads", headers=KEY).json()["threads"]
    assert [t["thread_id"] for t in threads] == ["t-old", "t-new"]
    assert threads[1]["client"] == "android"
    assert threads[0]["title"] == "pehla chat"
    assert set(threads[0]) == {"thread_id", "title", "client", "created_at", "updated_at"}


def test_list_limit(client):
    _send(client, "t1", "ek")
    _send(client, "t2", "do")
    _send(client, "t3", "teen")
    r = client.get("/v1/threads?limit=2", headers=KEY)
    assert [t["thread_id"] for t in r.json()["threads"]] == ["t3", "t2"]
    assert client.get("/v1/threads?limit=0", headers=KEY).status_code == 422
    assert client.get("/v1/threads?limit=101", headers=KEY).status_code == 422
    assert client.get("/v1/threads?limit=100", headers=KEY).status_code == 200


def test_title_from_first_message_only(client, store):
    _send(client, "t1", "  Kal ki   meeting\n ka agenda  ")
    first = store.rows["t1"]
    assert first.title == "Kal ki meeting ka agenda"
    created, updated = first.created_at, first.updated_at

    _send(client, "t1", "bilkul alag sawaal")
    second = store.rows["t1"]
    assert second.title == "Kal ki meeting ka agenda"  # title nahi badla
    assert second.created_at == created
    assert second.updated_at > updated  # sirf updated_at badha


def test_make_title():
    assert make_title("  hi \n\t there ") == "hi there"
    assert make_title("   ") == "Naya chat"
    long = "a" * 59 + " " + "b" * 40
    t = make_title(long)
    assert len(t) <= 60 and t.endswith("…") and t == "a" * 59 + "…"
    assert make_title("x" * 60) == "x" * 60  # theek 60 = poora


def test_touch_error_does_not_break_stream(settings, make_graph):
    graph, _ = make_graph("Namaste")
    with TestClient(create_app(settings=settings, graph=graph, thread_store=BrokenStore())) as c:
        r = _send(c, "t1", "hi")
        assert "Namaste" in r.text and "event: error" not in r.text
        r = c.get("/v1/threads", headers=KEY)
        assert r.status_code == 503


def test_default_store_is_in_memory(settings, make_graph):
    graph, _ = make_graph("ok")
    with TestClient(create_app(settings=settings, graph=graph)) as c:
        _send(c, "t1", "hello")
        assert [t["thread_id"] for t in c.get("/v1/threads", headers=KEY).json()["threads"]] == ["t1"]
