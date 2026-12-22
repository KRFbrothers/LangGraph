"""Phase 6A: strict origin-based CORS (alag Web UI ke liye)."""

from fastapi.testclient import TestClient

from app.main import create_app

ALLOWED = "https://my-app.vercel.app"
PREFLIGHT = {
    "Access-Control-Request-Method": "POST",
    "Access-Control-Request-Headers": "authorization,content-type",
}


def _client(settings, make_graph, origins: str) -> TestClient:
    graph, _ = make_graph("ok")
    s = settings.model_copy(update={"cors_allowed_origins": origins})
    return TestClient(create_app(settings=s, graph=graph))


def test_cors_origins_parsing(settings):
    s = settings.model_copy(
        update={"cors_allowed_origins": " http://localhost:3000 , ,https://a.app/,*,http://localhost:3000"}
    )
    # Khaali hata, "/" hata, "*" kabhi nahi, duplicate ek baar.
    assert s.cors_origins == ["http://localhost:3000", "https://a.app"]
    assert settings.cors_origins == []  # default khaali = CORS band


def test_preflight_allowed_origin(settings, make_graph):
    with _client(settings, make_graph, f"http://localhost:3000,{ALLOWED}") as c:
        r = c.options("/v1/threads", headers={"Origin": ALLOWED, **PREFLIGHT})
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == ALLOWED  # kabhi "*" nahi
    assert "access-control-allow-credentials" not in r.headers  # cookies band
    assert "POST" in r.headers["access-control-allow-methods"]
    assert "authorization" in r.headers["access-control-allow-headers"].lower()


def test_preflight_unknown_origin_gets_no_header(settings, make_graph):
    with _client(settings, make_graph, ALLOWED) as c:
        r = c.options("/v1/threads", headers={"Origin": "https://evil.example", **PREFLIGHT})
    assert "access-control-allow-origin" not in r.headers


def test_simple_request_header_only_for_allowed_origin(settings, make_graph):
    with _client(settings, make_graph, ALLOWED) as c:
        ok = c.get("/health", headers={"Origin": ALLOWED})
        bad = c.get("/health", headers={"Origin": "https://evil.example"})
    assert ok.headers["access-control-allow-origin"] == ALLOWED
    assert "access-control-allow-origin" not in bad.headers


def test_no_cors_when_unset(settings, make_graph):
    with _client(settings, make_graph, "") as c:
        r = c.options("/v1/threads", headers={"Origin": ALLOWED, **PREFLIGHT})
    assert "access-control-allow-origin" not in r.headers


def test_wildcard_never_allowed(settings, make_graph):
    with _client(settings, make_graph, "*") as c:
        r = c.options("/v1/threads", headers={"Origin": ALLOWED, **PREFLIGHT})
    assert "access-control-allow-origin" not in r.headers
