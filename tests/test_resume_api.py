"""Phase 5B: API par /mail ka approval: approval_required SSE event aur POST .../runs/resume.

Nakli writers + memory ledger (tests/write_fakes.py). Internet nahi.
"""

import json

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.write_fakes import EVENT, EVENT_JSON, MAIL, MAIL_JSON, Rig

KEY = {"X-API-Key": "test-key"}


def events(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.strip().split("\n\n"):
        ev, data = "message", ""
        for line in block.splitlines():
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: "):
                data += line[6:]
        out.append((ev, json.loads(data) if data else {}))
    return out


@pytest.fixture
def rig():
    return Rig(MAIL_JSON, chat_replies=("Chat ka jawab",))


@pytest.fixture
def client(settings, rig):
    app = create_app(settings=settings, graph=rig.graph, approvals=rig.service)
    with TestClient(app) as c:
        yield c


def start(client, text=MAIL) -> tuple[str, list]:
    tid = client.post("/v1/threads", headers=KEY).json()["thread_id"]
    r = client.post(f"/v1/threads/{tid}/runs/stream", headers=KEY, json={"message": text})
    assert r.status_code == 200
    return tid, events(r.text)


def resume(client, tid, action_id, decision="approve", headers=KEY):
    return client.post(f"/v1/threads/{tid}/runs/resume", headers=headers,
                       json={"action_id": action_id, "decision": decision})


def test_mail_stream_sends_approval_required_then_done(client, rig):
    tid, evs = start(client)
    names = [e for e, _ in evs]
    assert names == ["approval_required", "done"]
    approval = evs[0][1]
    assert approval["kind"] == "gmail_draft" and len(approval["action_id"]) == 20
    assert "To: ravi@example.com" in approval["preview"] and approval["expires_at"]
    assert evs[1][1] == {"thread_id": tid, "status": "awaiting_approval"}
    assert rig.google_calls == 0


def test_resume_approve_streams_confirmation_once(client, rig):
    tid, evs = start(client)
    aid = evs[0][1]["action_id"]
    r = resume(client, tid, aid)
    assert r.status_code == 200
    out = events(r.text)
    assert [e for e, _ in out] == ["token", "done"]
    assert "Draft ban gaya" in out[0][1]["text"]
    assert out[1][1] == {"thread_id": tid, "status": "done"}
    assert len(rig.gmail.calls) == 1
    # Dobara click: 409, Google call phir bhi 1.
    again = resume(client, tid, aid)
    assert again.status_code == 409
    assert len(rig.gmail.calls) == 1
    hist = client.get(f"/v1/threads/{tid}/messages", headers=KEY).json()["messages"]
    assert [m["role"] for m in hist] == ["user", "assistant"]


def test_resume_reject(client, rig):
    tid, evs = start(client)
    out = events(resume(client, tid, evs[0][1]["action_id"], "reject").text)
    assert out[-1][1]["status"] == "rejected" and rig.google_calls == 0


def test_mail_without_email_gets_plain_answer(client, rig):
    _, evs = start(client, "/mail Ravi ko hi bolo")
    assert evs[0][0] == "token" and "email address" in evs[0][1]["text"]
    assert rig.store.rows == {}


def test_event_approve(settings):
    rig = Rig(EVENT_JSON)
    with TestClient(create_app(settings=settings, graph=rig.graph, approvals=rig.service)) as c:
        tid, evs = start(c, EVENT)
        assert evs[0][1]["kind"] == "calendar_event"
        out = events(resume(c, tid, evs[0][1]["action_id"]).text)
    assert out[-1][1]["status"] == "done" and len(rig.calendar.calls) == 1


def test_wrong_action_id_is_409(client, rig):
    tid, _ = start(client)
    r = resume(client, tid, "a" * 20)
    assert r.status_code == 409 and "khula nahi" in r.json()["detail"]
    assert rig.google_calls == 0


def test_bad_body_is_422(client):
    tid, evs = start(client)
    assert resume(client, tid, "XYZ").status_code == 422
    assert resume(client, tid, evs[0][1]["action_id"], "send").status_code == 422


def test_resume_needs_owner(client, rig):
    tid, evs = start(client)
    r = resume(client, tid, evs[0][1]["action_id"], headers={"X-API-Key": "galat"})
    assert r.status_code == 401 and rig.google_calls == 0


def test_new_message_makes_old_approve_stale(client, rig):
    tid, evs = start(client)
    aid = evs[0][1]["action_id"]
    r = client.post(f"/v1/threads/{tid}/runs/stream", headers=KEY, json={"message": "hi"})
    text = "".join(d.get("text", "") for e, d in events(r.text) if e == "token")
    assert text == "Chat ka jawab"
    assert resume(client, tid, aid).status_code == 409
    assert rig.store.rows[aid].status == "superseded" and rig.google_calls == 0


def test_resume_503_when_write_off(settings, make_graph):
    graph, _ = make_graph("x")
    with TestClient(create_app(settings=settings, graph=graph)) as c:
        r = c.post("/v1/threads/t1/runs/resume", headers=KEY,
                   json={"action_id": "a" * 20, "decision": "approve"})
        assert r.status_code == 503


def test_mail_when_write_off_says_band(settings, make_graph):
    graph, _ = make_graph("x")
    with TestClient(create_app(settings=settings, graph=graph)) as c:
        r = c.post("/v1/threads/t1/runs/stream", headers=KEY, json={"message": MAIL})
        evs = events(r.text)
        assert evs[0][0] == "token" and "Write band hai" in evs[0][1]["text"]


def test_test_page_has_approve_buttons(client):
    html = client.get("/").text
    assert "approval_required" in html and "/runs/resume" in html
    assert "Approve" in html and "Reject" in html


# ---------- main.py: write kab on hota hai ----------
class _Conn:
    def __init__(self, fail):
        self.fail = fail
        self.sql = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, stmt, *a):
        if self.fail:
            raise RuntimeError("db down")
        self.sql.append(stmt)


class _Pool:
    def __init__(self, fail=False):
        self.conn = _Conn(fail)

    def connection(self):
        return self.conn


async def test_setup_write_off_cases(settings):
    from app.main import WRITE_OFF_FLAG, WRITE_OFF_NO_GOOGLE, WRITE_OFF_NO_TABLE, _setup_write
    from tests.google_fakes import FakeGoogle

    assert await _setup_write(settings, _Pool(), None, None, None, None) == (None, None, WRITE_OFF_FLAG)
    on = settings.model_copy(update={"google_write_enabled": True})
    assert await _setup_write(on, _Pool(), None, None, None, None) == (None, None, WRITE_OFF_NO_GOOGLE)
    google, http = FakeGoogle().oauth("rt", write_enabled=True)
    assert await _setup_write(on, _Pool(fail=True), http, google, None, None) == (
        None, None, WRITE_OFF_NO_TABLE)
    pool = _Pool()
    service, flow, reason = await _setup_write(on, pool, http, google, object(), object())
    assert reason is None and service is not None and flow.ttl_minutes == 15
    assert len(pool.conn.sql) == 2  # table + unique index
