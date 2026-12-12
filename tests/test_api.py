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
