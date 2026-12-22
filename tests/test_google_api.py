"""/v1/google/* endpoints: connect, callback (token ek baar dikhna), check."""

import pytest
from fastapi.testclient import TestClient

from app.google.oauth import make_state
from app.main import create_app
from app.google.oauth import CALENDAR_EVENTS, CALENDAR_READONLY, GMAIL_COMPOSE, GMAIL_READONLY
from tests.google_fakes import ALL4, FakeGoogle

KEY = {"X-API-Key": "test-key"}


@pytest.fixture
def fake():
    return FakeGoogle()


@pytest.fixture
def make_client(settings, make_graph, fake):
    def _make(refresh_token="", with_google=True, write_enabled=False):
        graph, _ = make_graph("x")
        google = fake.oauth(refresh_token, write_enabled=write_enabled)[0] if with_google else None
        return TestClient(create_app(settings=settings, graph=graph, google=google),
                          base_url="https://agent.example.run.app")
    return _make


def state(settings):
    return make_state(settings.jwt_secret.get_secret_value())


def test_owner_only(make_client):
    with make_client() as c:
        assert c.get("/v1/google/status").status_code == 401
        assert c.post("/v1/google/connect").status_code == 401
        assert c.post("/v1/google/check").status_code == 401


def test_status_when_off_shows_reason_and_redirect(make_client):
    with make_client(with_google=False) as c:
        s = c.get("/v1/google/status", headers=KEY).json()
        assert s["enabled"] is False and "GOOGLE_OAUTH_CLIENT_ID" in s["reason"]
        assert s["redirect_uri"] == "https://agent.example.run.app/v1/google/callback"
        assert c.post("/v1/google/connect", headers=KEY).status_code == 503


def test_redirect_uri_https_on_cloud_run_http(settings, make_graph, fake):
    """Cloud Run andar http dikhata hai; Google ko https wala URI jaana chahiye."""
    graph, _ = make_graph("x")
    app = create_app(settings=settings, graph=graph, google=fake.oauth()[0])
    with TestClient(app, base_url="http://agent.example.run.app") as c:
        assert c.get("/v1/google/status", headers=KEY).json()["redirect_uri"].startswith("https://")
    with TestClient(app, base_url="http://localhost:8000") as c:
        uri = c.get("/v1/google/status", headers=KEY).json()["redirect_uri"]
        assert uri == "http://localhost:8000/v1/google/callback"
    fixed = settings.model_copy(update={"google_oauth_redirect_url": "https://my.app/v1/google/callback"})
    with TestClient(create_app(settings=fixed, graph=graph, google=fake.oauth()[0])) as c:
        assert c.get("/v1/google/status", headers=KEY).json()["redirect_uri"] == "https://my.app/v1/google/callback"


def test_connect_gives_google_link(make_client):
    with make_client() as c:
        s = c.get("/v1/google/status", headers=KEY).json()
        assert s["enabled"] is True and s["connected"] is False
        url = c.post("/v1/google/connect", headers=KEY).json()["auth_url"]
        assert url.startswith("https://accounts.google.com/") and "gmail.readonly" in url


def test_callback_shows_token_once_for_owner(make_client, settings, fake):
    with make_client() as c:
        r = c.get("/v1/google/callback", params={"code": "good", "state": state(settings)})
    assert r.status_code == 200
    assert "rt-good" in r.text and "GOOGLE_REFRESH_TOKEN" in r.text
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["referrer-policy"] == "no-referrer"
    token_call = next(f for u, f in fake.calls if u.endswith("/token"))
    assert token_call["redirect_uri"] == "https://agent.example.run.app/v1/google/callback"
    assert fake.revoked == []


def test_callback_rejects_bad_state(make_client):
    with make_client() as c:
        for params in ({"code": "good"}, {"code": "good", "state": "nakli"}):
            r = c.get("/v1/google/callback", params=params)
            assert r.status_code == 400 and "rt-good" not in r.text


def test_callback_other_account_gets_nothing(make_client, settings, fake):
    with make_client() as c:
        r = c.get("/v1/google/callback", params={"code": "other", "state": state(settings)})
    assert r.status_code == 403 and "rt-other" not in r.text and "OWNER_EMAIL" in r.text
    assert fake.revoked == ["rt-other"]  # galat account ka token turant band


def test_callback_needs_both_boxes(make_client, settings, fake):
    with make_client() as c:
        r = c.get("/v1/google/callback", params={"code": "noscope", "state": state(settings)})
    assert r.status_code == 400 and "rt-noscope" not in r.text and "dono box" in r.text
    assert fake.revoked == ["rt-noscope"]


def test_callback_user_said_no_and_bad_code(make_client, settings):
    with make_client() as c:
        r = c.get("/v1/google/callback", params={"error": "access_denied", "state": state(settings)})
        assert r.status_code == 400 and "Allow nahi" in r.text
        r = c.get("/v1/google/callback", params={"code": "bad", "state": state(settings)})
        assert r.status_code == 400
        r = c.get("/v1/google/callback", params={"code": "norefresh", "state": state(settings)})
        assert r.status_code == 400 and "refresh token nahi diya" in r.text


def test_callback_when_google_off(make_client, settings):
    with make_client(with_google=False) as c:
        r = c.get("/v1/google/callback", params={"code": "good", "state": state(settings)})
    assert r.status_code == 503


def test_check(make_client, fake):
    with make_client(refresh_token="rt-saved") as c:
        assert c.get("/v1/google/status", headers=KEY).json()["connected"] is True
        assert c.post("/v1/google/check", headers=KEY).json() == {
            "ok": True, "email": "owner@example.com", "reason": None,
            "write_ok": None}  # flag off: write ka zikr hi nahi
        fake.refresh_error = "invalid_grant"
    with make_client(refresh_token="rt-saved") as c:
        body = c.post("/v1/google/check", headers=KEY).json()
        assert body["ok"] is False and "dobara" in body["reason"]


def test_check_without_refresh_token(make_client):
    with make_client() as c:
        body = c.post("/v1/google/check", headers=KEY).json()
        assert body["ok"] is False and "GOOGLE_REFRESH_TOKEN" in body["reason"]


def test_test_page_has_google_buttons(make_client):
    with make_client() as c:
        html = c.get("/").text
    assert "Google connect karo" in html and "/v1/google/connect" in html


# ---------- Phase 5A: GOOGLE_WRITE_ENABLED ----------


def _scopes_in(url: str) -> set[str]:
    from urllib.parse import parse_qs, urlparse

    return set(parse_qs(urlparse(url).query)["scope"][0].split())


def test_connect_flag_off_asks_only_read(make_client):
    with make_client() as c:
        url = c.post("/v1/google/connect", headers=KEY).json()["auth_url"]
    assert _scopes_in(url) == {GMAIL_READONLY, CALENDAR_READONLY}
    assert "compose" not in url and "calendar.events" not in url


def test_connect_flag_on_asks_four(make_client):
    with make_client(write_enabled=True) as c:
        url = c.post("/v1/google/connect", headers=KEY).json()["auth_url"]
    assert _scopes_in(url) == {GMAIL_READONLY, CALENDAR_READONLY, GMAIL_COMPOSE, CALENDAR_EVENTS}


def test_callback_flag_on_needs_four_boxes(make_client, settings, fake):
    """Flag on par sirf 2 read box tick kiye = token revoke, chaaron box wala message."""
    with make_client(write_enabled=True) as c:
        r = c.get("/v1/google/callback", params={"code": "good", "state": state(settings)})
    assert r.status_code == 400 and "rt-good" not in r.text and "chaaron box" in r.text
    assert fake.revoked == ["rt-good"]


def test_callback_flag_on_all_four_shows_token(make_client, settings, fake):
    with make_client(write_enabled=True) as c:
        r = c.get("/v1/google/callback", params={"code": "write", "state": state(settings)})
    assert r.status_code == 200 and "rt-write" in r.text
    assert fake.revoked == []


def test_callback_flag_off_accepts_extra_write_scopes(make_client, settings, fake):
    """Flag off par 4 scopes wala token bhi chalega (sirf 2 read zaroori hain)."""
    with make_client() as c:
        r = c.get("/v1/google/callback", params={"code": "write", "state": state(settings)})
    assert r.status_code == 200 and fake.revoked == []


def test_check_flag_on_reports_write(make_client, fake):
    # Purana read-only token: padhna ok, write nahi
    with make_client(refresh_token="rt-saved", write_enabled=True) as c:
        body = c.post("/v1/google/check", headers=KEY).json()
    assert body["ok"] is True and body["write_ok"] is False and "chaaron box" in body["reason"]
    # Naya 4 scope wala token
    fake.refresh_scope = ALL4
    with make_client(refresh_token="rt-saved", write_enabled=True) as c:
        body = c.post("/v1/google/check", headers=KEY).json()
    assert body == {"ok": True, "email": "owner@example.com", "reason": None, "write_ok": True}


def test_check_flag_off_ignores_write_scopes(make_client, fake):
    fake.refresh_scope = ALL4
    with make_client(refresh_token="rt-saved") as c:
        body = c.post("/v1/google/check", headers=KEY).json()
    assert body["ok"] is True and body["write_ok"] is None
