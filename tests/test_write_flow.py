"""Phase 5B: /mail aur /event ka write path, interrupt() approval ke saath.

Nakli writers, nakli Gemini, memory wala ledger. Yahan pakka karte hain:
- interrupt par graph rukta hai aur Google call 0
- approve = 1 call, reject = 0, double approve = 1, 16 min baad = expired aur 0
- naya message beech mein = superseded aur 0, galat action_id = error
- bina ledger claim ke nakli Command(resume=approve) = 0 call
- To address command mein na ho = koi row nahi, Gemini call bhi nahi
- flag off / eval graph = "Write band hai"; normal chat "mail kar do" = koi write nahi
"""

from datetime import datetime

import pytest
from langchain_core.messages import HumanMessage
from langgraph.types import Command

from app.approvals.service import DecideError, open_approval
from app.google.calendar_write import CalendarWriter
from app.google.gmail_write import GmailWriteError, GmailWriter
from app.google.oauth import GoogleAuthError
from app.graph.main_graph import build_graph
from app.graph.state import Context
from app.graph.write_flow import (
    BUSY,
    NEED_EMAIL,
    NEED_WHEN,
    NO_SCOPE,
    ONE_EMAIL,
    WRITE_OFF,
    parse_json_reply,
    write_command_of,
)
from app.llm.rate_limit import InMemoryDailyCounter
from tests.conftest import fake_model
from tests.google_fakes import ALL4, DRAFTS, EVENTS, FakeGoogle
from tests.write_fakes import (
    EVENT,
    EVENT_JSON,
    MAIL,
    MAIL_JSON,
    FakeAuth,
    FakeGmail,
    Rig,
    SlowModel,
)

TID = "t-write"
CFG = {"configurable": {"thread_id": TID}}


async def send(rig: Rig, text: str, client: str = "web", cfg=CFG) -> dict:
    return await rig.graph.ainvoke(
        {"messages": [HumanMessage(text)], "client": client}, cfg, context=Context()
    )


async def pending_id(rig: Rig, cfg=CFG) -> str:
    value = open_approval(await rig.graph.aget_state(cfg))
    assert value is not None
    return value["action_id"]


async def decide_and_run(rig: Rig, action_id: str, decision: str, cfg=CFG):
    decided = await rig.service.decide(rig.graph, TID, action_id, decision, via="web")
    return decided, await rig.service.run(rig.graph, decided, cfg)


def last_text(out: dict) -> str:
    return out["messages"][-1].content


# ---------- chhote helpers ----------
def test_write_command_of():
    assert write_command_of("/mail a@b.com hi") == "/mail"
    assert write_command_of("  /EVENT kal") == "/event"
    assert write_command_of("/mailbox") is None
    assert write_command_of("mail kar do") is None
    assert write_command_of("") is None


def test_parse_json_reply_handles_code_fence():
    assert parse_json_reply('```json\n{"subject": "x"}\n```') == {"subject": "x"}
    with pytest.raises(ValueError):
        parse_json_reply("koi json nahi")


# ---------- interrupt + approve / reject ----------
async def test_mail_pauses_at_interrupt_with_zero_google_calls():
    rig = Rig(MAIL_JSON)
    out = await send(rig, MAIL)
    assert "__interrupt__" in out
    value = out["__interrupt__"][0].value
    assert value["kind"] == "gmail_draft"
    assert len(value["action_id"]) == 20
    assert "To: ravi@example.com" in value["preview"]
    assert "bheja NAHI" in value["preview"]
    assert rig.google_calls == 0
    row = await rig.store.get(value["action_id"])
    assert row.status == "pending" and row.thread_id == TID and row.client == "web"
    assert row.payload["to"] == "ravi@example.com"
    # Gemini ko sirf command gayi (koi PDF, web ya memory nahi).
    sent = rig.model.seen[0]
    assert len(sent) == 2 and sent[1].content == MAIL[len("/mail "):]


async def test_approve_creates_exactly_one_draft():
    rig = Rig(MAIL_JSON)
    await send(rig, MAIL)
    aid = await pending_id(rig)
    decided, (text, final) = await decide_and_run(rig, aid, "approve")
    assert decided.outcome == "approved"
    assert final == "done"
    assert "Draft ban gaya" in text and "bheja NAHI" in text
    assert rig.gmail.calls == [(
        "ravi@example.com", "Kal ki meeting", "Hi Ravi, kal 11 baje ki meeting yaad dila raha hoon."
    )]
    assert (await rig.store.get(aid)).result == "draft1"
    assert open_approval(await rig.graph.aget_state(CFG)) is None


async def test_reject_makes_no_google_call():
    rig = Rig(MAIL_JSON)
    await send(rig, MAIL)
    aid = await pending_id(rig)
    _, (text, final) = await decide_and_run(rig, aid, "reject")
    assert final == "rejected" and "cancel" in text
    assert rig.google_calls == 0


async def test_double_approve_gives_one_call():
    rig = Rig(MAIL_JSON)
    await send(rig, MAIL)
    aid = await pending_id(rig)
    # Do click ek saath: dono ko khula interrupt dikhta hai, par claim sirf ek jeet-ta hai.
    first = await rig.service.decide(rig.graph, TID, aid, "approve", via="web")
    with pytest.raises(DecideError) as e:
        await rig.service.decide(rig.graph, TID, aid, "approve", via="web")
    assert "Pehle hi ho chuka" in e.value.message
    await rig.service.run(rig.graph, first, CFG)
    # Teesra click (sab khatam hone ke baad): interrupt hi nahi bacha.
    with pytest.raises(DecideError):
        await rig.service.decide(rig.graph, TID, aid, "approve", via="web")
    assert len(rig.gmail.calls) == 1


async def test_approve_after_16_minutes_is_expired_and_makes_no_call():
    rig = Rig(MAIL_JSON)
    await send(rig, MAIL)
    aid = await pending_id(rig)
    rig.clock.advance(16)
    decided, (text, final) = await decide_and_run(rig, aid, "approve")
    assert decided.outcome == "expired" and final == "expired"
    assert "15 minute" in text and "expire" in text
    assert rig.google_calls == 0


async def test_new_message_supersedes_open_approval():
    rig = Rig(MAIL_JSON)
    await send(rig, MAIL)
    aid = await pending_id(rig)
    # API yahi karta hai: naya run se pehle close_open.
    closed = await rig.service.close_open(TID)
    assert [r.action_id for r in closed] == [aid]
    out = await send(rig, "hi")
    assert last_text(out) == "Chat ka jawab"
    # LangGraph naye input par purana interrupt chhod deta hai (blueprint ka khula sawaal).
    assert open_approval(await rig.graph.aget_state(CFG)) is None
    with pytest.raises(DecideError):
        await rig.service.decide(rig.graph, TID, aid, "approve", via="web")
    assert (await rig.store.get(aid)).status == "superseded"
    assert rig.google_calls == 0


async def test_wrong_or_other_thread_action_id_is_refused():
    rig = Rig(MAIL_JSON, MAIL_JSON)
    await send(rig, MAIL)
    other = {"configurable": {"thread_id": "t-other"}}
    await send(rig, MAIL, cfg=other)
    other_id = await pending_id(rig, other)
    with pytest.raises(DecideError):
        await rig.service.decide(rig.graph, TID, "a" * 20, "approve", via="web")
    with pytest.raises(DecideError):
        await rig.service.decide(rig.graph, TID, other_id, "approve", via="web")
    assert rig.google_calls == 0


async def test_forged_resume_without_ledger_claim_makes_no_call():
    rig = Rig(MAIL_JSON)
    await send(rig, MAIL)
    aid = await pending_id(rig)
    # decide() ko chhod kar seedha resume = ledger mein approve nahi hua.
    out = await rig.graph.ainvoke(Command(resume={"decision": "approve"}), CFG, context=Context())
    assert "Approve pakka nahi hua" in last_text(out)
    assert rig.google_calls == 0
    assert (await rig.store.get(aid)).status == "superseded"


async def test_tampered_payload_is_not_sent():
    rig = Rig(MAIL_JSON)
    await send(rig, MAIL)
    aid = await pending_id(rig)
    row = rig.store.rows[aid]
    rig.store.rows[aid] = row.__class__(**{**row.__dict__, "payload": {**row.payload, "to": "evil@x.com"}})
    _, (text, final) = await decide_and_run(rig, aid, "approve")
    assert "match nahi" in text and final == "failed"
    assert rig.google_calls == 0


async def test_gmail_error_marks_failed():
    rig = Rig(MAIL_JSON, gmail=FakeGmail(error=GmailWriteError("Gmail error (500). Draft nahi bana.")))
    await send(rig, MAIL)
    aid = await pending_id(rig)
    _, (text, final) = await decide_and_run(rig, aid, "approve")
    assert final == "failed" and "Nahi bana" in text
    assert (await rig.store.get(aid)).error.startswith("Gmail error")


# ---------- prepare ke checks: koi row nahi ----------
async def test_mail_without_email_asks_and_makes_no_row_or_llm_call():
    rig = Rig()
    out = await send(rig, "/mail Ravi ko kal ki meeting yaad dilao")
    assert last_text(out) == NEED_EMAIL
    assert rig.store.rows == {} and rig.llm_calls == 0 and rig.google_calls == 0


async def test_mail_with_two_emails_is_refused():
    rig = Rig(MAIL_JSON)
    out = await send(rig, "/mail a@example.com aur b@example.com ko hi bolo")
    assert last_text(out) == ONE_EMAIL
    assert rig.store.rows == {} and rig.llm_calls == 0


async def test_to_always_comes_from_command_not_llm():
    """Model JSON mein koi aur address de bhi de, To command wala hi rahega."""
    rig = Rig('{"to": "evil@x.com", "subject": "S", "body": "B"}')
    out = await send(rig, MAIL)
    assert out["__interrupt__"][0].value["preview"].count("evil@x.com") == 0
    row = next(iter(rig.store.rows.values()))
    assert row.payload["to"] == "ravi@example.com"


async def test_flag_off_says_write_band_without_llm_or_row():
    rig = Rig(MAIL_JSON, google=FakeAuth(write_enabled=False))
    out = await send(rig, MAIL)
    assert last_text(out) == WRITE_OFF
    assert rig.store.rows == {} and rig.llm_calls == 0


async def test_graph_without_write_flow_says_band():
    """main.py: flag off, ya eval graph (checkpointer nahi) = write_flow None."""
    graph = build_graph(fake_model("x"), InMemoryDailyCounter(limit=10), write_off_reason="Eval mein band.")
    out = await graph.ainvoke({"messages": [HumanMessage(EVENT)]}, {}, context=Context())
    assert out["messages"][-1].content == "Eval mein band."
    graph2 = build_graph(fake_model("x"), InMemoryDailyCounter(limit=10))
    out = await graph2.ainvoke({"messages": [HumanMessage(MAIL)]}, {}, context=Context())
    assert out["messages"][-1].content == WRITE_OFF


async def test_normal_chat_mail_request_never_writes():
    rig = Rig(chat_replies=("Mail ke liye /mail command likho.",))
    out = await send(rig, "Ravi ko mail kar do ki meeting kal hai")
    assert last_text(out) == "Mail ke liye /mail command likho."
    assert rig.store.rows == {} and rig.llm_calls == 0 and rig.google_calls == 0
    assert open_approval(await rig.graph.aget_state(CFG)) is None


async def test_telegram_uses_same_approval_path():
    # Phase 5C: Telegram se bhi wahi interrupt, aur ledger mein client "telegram".
    rig = Rig(MAIL_JSON)
    out = await send(rig, MAIL, client="telegram")
    assert "__interrupt__" in out and rig.google_calls == 0
    row = await rig.store.get(out["__interrupt__"][0].value["action_id"])
    assert row.status == "pending" and row.client == "telegram"


async def test_missing_write_scope_stops_before_interrupt():
    rig = Rig(MAIL_JSON, google=FakeAuth(scopes_ok=False))
    out = await send(rig, MAIL)
    assert last_text(out) == NO_SCOPE
    assert "__interrupt__" not in out and rig.store.rows == {} and rig.llm_calls == 0


async def test_google_token_error_stops_before_interrupt():
    rig = Rig(MAIL_JSON, google=FakeAuth(error=GoogleAuthError("Google ne refresh token nahi maana.")))
    out = await send(rig, MAIL)
    assert "refresh token" in last_text(out)
    assert rig.store.rows == {}


async def test_llm_timeout_makes_no_row():
    rig = Rig(model=SlowModel(), llm_timeout=0.05)
    out = await send(rig, MAIL)
    assert "jawab nahi diya" in last_text(out)
    assert rig.store.rows == {} and "__interrupt__" not in out


async def test_bad_json_makes_no_row():
    rig = Rig("maaf karo, samajh nahi aaya")
    out = await send(rig, MAIL)
    assert "samajh nahi" in last_text(out) and rig.store.rows == {}


async def test_event_without_time_asks():
    rig = Rig('{"title": "Dentist", "date": "2026-12-24", "time": null, "minutes": null}')
    out = await send(rig, "/event kal dentist")
    assert last_text(out) == NEED_WHEN and rig.store.rows == {}


async def test_one_open_action_per_thread():
    """close_open ke bina doosra /mail (jaise koi row atki ho) = BUSY, nayi row nahi."""
    rig = Rig(MAIL_JSON, MAIL_JSON)
    await send(rig, MAIL)
    out = await send(rig, MAIL)
    assert last_text(out) == BUSY
    assert len(rig.store.rows) == 1


# ---------- event ----------
async def test_event_approve_creates_one_event():
    rig = Rig(EVENT_JSON)
    out = await send(rig, EVENT)
    value = out["__interrupt__"][0].value
    assert value["kind"] == "calendar_event"
    assert "koi guest nahi" in value["preview"]
    assert "5:00 PM se 5:30 PM IST" in value["preview"] and "24 Dec 2026" in value["preview"]
    _, (text, final) = await decide_and_run(rig, value["action_id"], "approve")
    assert final == "done" and "Event ban gaya" in text
    (event_id, title, start, minutes, _), = rig.calendar.calls
    assert event_id == value["action_id"] and title == "Dentist" and minutes == 30
    assert start.isoformat() == "2026-12-24T17:00:00+05:30"


async def test_event_default_duration_is_30():
    rig = Rig('{"title": "Call", "date": "2026-12-24", "time": "09:30", "minutes": null}')
    out = await send(rig, "/event kal subah 9:30 call")
    row = next(iter(rig.store.rows.values()))
    assert row.payload["minutes"] == 30 and "(30 min)" in out["__interrupt__"][0].value["preview"]


# ---------- asli 5A writers + nakli Google (end to end) ----------
def real_writers(fake: FakeGoogle):
    fake.refresh_scope = ALL4
    google, http = fake.oauth("rt-saved", write_enabled=True)
    return google, GmailWriter(http, google), CalendarWriter(http, google)


async def test_end_to_end_mail_goes_only_to_drafts():
    fake = FakeGoogle()
    google, gmail, cal = real_writers(fake)
    rig = Rig(MAIL_JSON, google=google, gmail=gmail, calendar=cal)
    await send(rig, MAIL)
    aid = await pending_id(rig)
    assert fake.writes == []  # interrupt tak Google ko kuch nahi gaya
    _, (text, final) = await decide_and_run(rig, aid, "approve")
    assert final == "done"
    assert [w["url"] for w in fake.writes] == [DRAFTS]
    assert all("/send" not in w["url"] for w in fake.writes)


async def test_end_to_end_event_has_no_guests_and_no_updates():
    fake = FakeGoogle()
    google, gmail, cal = real_writers(fake)
    rig = Rig(EVENT_JSON, google=google, gmail=gmail, calendar=cal)
    await send(rig, EVENT)
    aid = await pending_id(rig)
    _, (_, final) = await decide_and_run(rig, aid, "approve")
    assert final == "done"
    (w,) = fake.writes
    assert w["url"].startswith(EVENTS) and w["params"] == {"sendUpdates": "none"}
    assert "attendees" not in w["json"] and w["json"]["id"] == aid


async def test_execute_reads_status_not_resume_value():
    """Reject se resume, par ledger 'approved' ho (claim ho chuka) = ledger hi jeet-ta hai."""
    rig = Rig(EVENT_JSON)
    await send(rig, EVENT)
    aid = await pending_id(rig)
    await rig.store.claim(aid, TID, "approved", "web")
    out = await rig.graph.ainvoke(Command(resume={"decision": "reject"}), CFG, context=Context())
    assert "Event ban gaya" in last_text(out) and len(rig.calendar.calls) == 1


def test_execute_is_never_a_chat_tool():
    """LLM ko write tool bind nahi hota: write nodes chat/tools se alag hain."""
    rig = Rig()
    nodes = set(rig.graph.get_graph().nodes)
    assert {"write_prepare", "write_approval", "write_execute", "write_cancel"} <= nodes
    assert "tools" not in nodes


async def test_naive_datetime_check():
    # IST fixed: event ka start hamesha +05:30
    rig = Rig(EVENT_JSON)
    await send(rig, EVENT)
    row = next(iter(rig.store.rows.values()))
    assert datetime.fromisoformat(row.payload["start"]).utcoffset().total_seconds() == 19800
