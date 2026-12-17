"""/v1/jobs/morning-brief aur /v1/briefs/today: kaun chala sakta hai, kya milta hai."""

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.brief_fakes import FakeWorkspace, make_brief

KEY = {"X-API-Key": "test-key"}
JOB = "/v1/jobs/morning-brief"
SA = "brief-scheduler@proj.iam.gserviceaccount.com"


class FakeVerify:
    """Google ke OIDC check ki jagah: token -> claims."""

    def __init__(self, claims):
        self.claims = claims
        self.audiences = None

    def __call__(self, token, audiences):
        self.audiences = audiences
        if token != "good-oidc":
            raise ValueError("bad token")
        return self.claims


@pytest.fixture
def make_client(settings, make_graph):
    def _make(ws=None, with_brief=True, claims=None):
        from app.brief.scheduler_auth import SchedulerAuth

        graph, _ = make_graph("x")
        brief = make_brief(ws or FakeWorkspace())[0] if with_brief else None
        verify = FakeVerify(claims if claims is not None else {"email": SA, "email_verified": True})
        sched = SchedulerAuth(SA, verify=verify)
        client = TestClient(create_app(settings=settings, graph=graph, brief=brief, scheduler_auth=sched),
                            base_url="https://agent.example.run.app")
        return client, verify
    return _make


def test_needs_login(make_client):
    c, _ = make_client()
    with c:
        assert c.post(JOB).status_code == 401
        assert c.get("/v1/briefs/today").status_code == 401
        assert c.post(JOB, headers={"Authorization": "Bearer junk"}).status_code == 401


def test_owner_runs_then_cached(make_client):
    c, _ = make_client()
    with c:
        r = c.get("/v1/briefs/today", headers=KEY).json()
        assert r["enabled"] and r["brief"] is None and r["email_mode"] == "subject"
        assert r["scheduler_ready"] is True
        r = c.post(JOB, headers=KEY)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["cached"] is False and body["brief"]["day"] == "2026-12-18"
        assert body["brief"]["used_llm"] is True
        assert c.post(JOB, headers=KEY).json()["cached"] is True
        assert c.post(f"{JOB}?force=true", headers=KEY).json()["cached"] is False
        today = c.get("/v1/briefs/today", headers=KEY).json()
        assert today["brief"]["text"].startswith("**Aaj ka calendar**")


def test_scheduler_token_works(make_client):
    c, verify = make_client()
    with c:
        r = c.post(JOB, headers={"Authorization": "Bearer good-oidc"})
        assert r.status_code == 200, r.text
        assert "https://agent.example.run.app/v1/jobs/morning-brief" in verify.audiences
        # Scheduler force nahi kar sakta (Gemini ki faltu call)
        r = c.post(f"{JOB}?force=true", headers={"Authorization": "Bearer good-oidc"})
        assert r.status_code == 403
        # Scheduler token se brief padhna nahi
        assert c.get("/v1/briefs/today", headers={"Authorization": "Bearer good-oidc"}).status_code == 401


@pytest.mark.parametrize("claims", [
    {"email": "someone-else@proj.iam.gserviceaccount.com", "email_verified": True},
    {"email": SA, "email_verified": False},
    {},
])
def test_wrong_scheduler_account_rejected(make_client, claims):
    c, _ = make_client(claims=claims)
    with c:
        assert c.post(JOB, headers={"Authorization": "Bearer good-oidc"}).status_code == 401


def test_audience_override(settings, make_graph):
    from app.brief.scheduler_auth import SchedulerAuth

    s = settings.model_copy(update={"brief_job_audience": "https://custom.example"})
    verify = FakeVerify({"email": SA, "email_verified": True})
    graph, _ = make_graph("x")
    app = create_app(settings=s, graph=graph, brief=make_brief()[0],
                     scheduler_auth=SchedulerAuth(SA, verify=verify))
    with TestClient(app, base_url="https://agent.example.run.app") as c:
        assert c.post(JOB, headers={"Authorization": "Bearer good-oidc"}).status_code == 200
    assert verify.audiences == ["https://custom.example"]


def test_brief_error_is_503(make_client):
    ws = FakeWorkspace()
    ws.gmail_status = 500
    ws.calendar_status = 500
    c, _ = make_client(ws=ws)
    with c:
        r = c.post(JOB, headers=KEY)
        assert r.status_code == 503 and "Brief nahi bana" in r.json()["detail"]


def test_disabled_shows_reason(make_client):
    c, _ = make_client(with_brief=False)
    with c:
        r = c.get("/v1/briefs/today", headers=KEY).json()
        assert r["enabled"] is False and "Google" in r["reason"]
        assert c.post(JOB, headers=KEY).status_code == 503


def test_test_page_has_brief_section(make_client):
    c, _ = make_client()
    with c:
        html = c.get("/").text
        assert 'id="briefRun"' in html and "Abhi banao" in html
