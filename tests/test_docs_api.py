import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.rag.service import DocService
from tests.fakes import FakeEmbedder, MemoryDocRepo, MemoryStorage, make_pdf

KEY = {"X-API-Key": "test-key"}


@pytest.fixture
def docs():
    return DocService(MemoryDocRepo(), MemoryStorage(), FakeEmbedder(), max_upload_bytes=200_000)


@pytest.fixture
def client(settings, make_graph, docs):
    graph, _ = make_graph("ok")
    with TestClient(create_app(settings=settings, graph=graph, docs=docs)) as c:
        yield c


def _upload(client, name="report.pdf", data=None):
    data = data or make_pdf(["Intro", "Total budget 5 lakh hai"])
    return client.post("/v1/docs/upload", headers=KEY, files={"file": (name, data, "application/pdf")})


def test_docs_need_login(client):
    assert client.get("/v1/docs").status_code == 401
    assert client.post("/v1/docs/upload", files={"file": ("a.pdf", b"%PDF-", "application/pdf")}).status_code == 401


def test_upload_list_search_delete(client):
    r = _upload(client)
    assert r.status_code == 200, r.text
    doc = r.json()["document"]
    assert doc["status"] == "ready" and doc["page_count"] == 2 and not r.json()["duplicate"]

    assert _upload(client).json()["duplicate"] is True

    listed = client.get("/v1/docs", headers=KEY).json()["documents"]
    assert [d["filename"] for d in listed] == ["report.pdf"]

    hits = client.post("/v1/docs/search", headers=KEY, json={"query": "budget"}).json()["hits"]
    assert hits[0]["page"] == 2 and hits[0]["filename"] == "report.pdf"

    assert client.delete(f"/v1/docs/{doc['id']}", headers=KEY).status_code == 204
    assert client.delete(f"/v1/docs/{doc['id']}", headers=KEY).status_code == 404
    assert client.get("/v1/docs", headers=KEY).json()["documents"] == []


def test_upload_rejects_non_pdf_and_too_big(client):
    r = client.post("/v1/docs/upload", headers=KEY, files={"file": ("a.txt", b"hello", "text/plain")})
    assert r.status_code == 400 and "PDF" in r.json()["detail"]
    big = b"%PDF-1.4\n" + b"0" * 300_000
    r = _upload(client, data=big)
    assert r.status_code == 400 and "MB" in r.json()["detail"]


def test_status_endpoint(client):
    assert client.get("/v1/docs/status", headers=KEY).json() == {"enabled": True, "reason": None}


def test_docs_off_gives_clear_503(settings, make_graph):
    graph, _ = make_graph("ok")
    with TestClient(create_app(settings=settings, graph=graph)) as c:
        r = c.get("/v1/docs", headers=KEY)
        assert r.status_code == 503 and "SUPABASE_URL" in r.json()["detail"]
        st = c.get("/v1/docs/status", headers=KEY).json()
        assert st["enabled"] is False and "SUPABASE_URL" in st["reason"]
        # chat phir bhi chalta hai
        assert c.post("/v1/threads", headers=KEY).status_code == 200


def test_settings_docs_enabled_flag(settings):
    assert settings.docs_enabled is False
    on = settings.model_copy(update={"supabase_url": "https://x.supabase.co"})
    from pydantic import SecretStr

    on = on.model_copy(update={"supabase_secret_key": SecretStr("sb_secret_x")})
    assert on.docs_enabled is True
