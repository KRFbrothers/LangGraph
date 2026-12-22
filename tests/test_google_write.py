"""Phase 5A: GmailWriter (sirf draft) aur CalendarWriter (sirf event) ke tests.

Nakli Google (tests/google_fakes.py), internet nahi. Yahan pakka karte hain:
- flag off = koi Google call nahi
- Gmail: MIME sahi, sirf /drafts URL, /send kabhi nahi, galat fields reject
- Calendar: attendees kabhi nahi, sendUpdates=none, IST time, 409 = pehle ban chuka
- dono: 401 par ek baar retry, 403 permission par saaf Hinglish message
- writers chat graph ke tools mein nahi hain
"""

import base64
import email
import email.policy
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.google.calendar_write import (
    CalendarWriteError,
    CalendarWriter,
    build_body,
    check_event,
)
from app.google.gmail_write import GmailWriteError, GmailWriter, check_draft
from tests.google_fakes import ALL4, DRAFTS, EVENTS, INSUFFICIENT, FakeGoogle

EID = "abc123def456ghi789uv"  # 20 akshar, sirf a-v + 0-9


def writers(fake: FakeGoogle, write_enabled: bool = True):
    fake.refresh_scope = ALL4
    google, http = fake.oauth("rt-saved", write_enabled=write_enabled)
    return GmailWriter(http, google), CalendarWriter(http, google), http


def decode_raw(raw: str) -> email.message.EmailMessage:
    data = base64.urlsafe_b64decode(raw.encode())
    return email.message_from_bytes(data, policy=email.policy.default)


# ---------- flag off ----------


async def test_flag_off_makes_no_google_call():
    fake = FakeGoogle()
    gmail, cal, http = writers(fake, write_enabled=False)
    with pytest.raises(GmailWriteError, match="Write band"):
        await gmail.create_draft("ravi@example.com", "Hi", "Hello")
    with pytest.raises(CalendarWriteError, match="Write band"):
        await cal.create_event(EID, "Test", datetime(2026, 12, 24, 17, 0), 30)
    assert fake.writes == [] and fake.refresh_count == 0  # token bhi nahi liya
    await http.aclose()


# ---------- Gmail draft ----------


async def test_draft_mime_and_url():
    fake = FakeGoogle()
    gmail, _, http = writers(fake)
    draft_id = await gmail.create_draft("Ravi Kumar <ravi@example.com>", "Kal ki meeting", "Namaste Ravi,\nKal 5 baje?")
    assert draft_id == "draft1"
    [w] = fake.writes
    assert w["method"] == "POST" and w["url"] == DRAFTS
    assert w["auth"] == "Bearer at1"
    msg = decode_raw(w["json"]["message"]["raw"])
    assert msg["To"] == "ravi@example.com"  # sirf address, naam nahi
    assert msg["Subject"] == "Kal ki meeting"
    assert msg["From"] is None  # Gmail khud lagata hai
    assert msg.get_content_type() == "text/plain"
    assert "Kal 5 baje?" in msg.get_content()
    await http.aclose()


async def test_draft_unicode_subject_and_body():
    fake = FakeGoogle()
    gmail, _, http = writers(fake)
    await gmail.create_draft("ravi@example.com", "Shukriya 🙏 café", "Body ✓")
    msg = decode_raw(fake.writes[0]["json"]["message"]["raw"])
    assert msg["Subject"] == "Shukriya 🙏 café" and "Body ✓" in msg.get_content()
    await http.aclose()


@pytest.mark.parametrize("to", [
    "ravi@example.com, sita@example.com",  # 2 recipients
    "ravi@example.com; sita@example.com",
    "ravi@example.com\nBcc: chor@evil.com",  # header injection
    "not-an-email",
    "",
    "ravi@localhost",
])
def test_draft_rejects_bad_to(to):
    with pytest.raises(GmailWriteError):
        check_draft(to, "Hi", "Hello")


@pytest.mark.parametrize("subject", [
    "Hi\nBcc: chor@evil.com",  # header injection
    "Hi\r\nX-Extra: 1",
    "",
    "x" * 201,
])
def test_draft_rejects_bad_subject(subject):
    with pytest.raises(GmailWriteError):
        check_draft("ravi@example.com", subject, "Hello")


def test_draft_body_limits():
    assert check_draft("ravi@example.com", "Hi", "x" * 5000).body == "x" * 5000
    with pytest.raises(GmailWriteError, match="5000"):
        check_draft("ravi@example.com", "Hi", "x" * 5001)
    with pytest.raises(GmailWriteError, match="body"):
        check_draft("ravi@example.com", "Hi", "   ")


async def test_bad_draft_makes_no_google_call():
    fake = FakeGoogle()
    gmail, _, http = writers(fake)
    with pytest.raises(GmailWriteError):
        await gmail.create_draft("a@example.com, b@example.com", "Hi", "Hello")
    assert fake.writes == []
    await http.aclose()


async def test_gmail_writer_never_sends():
    """Send ka function hi nahi, aur koi bhi call /send URL par nahi jaati."""
    assert not [n for n in dir(GmailWriter) if "send" in n.lower()]
    fake = FakeGoogle()
    gmail, _, http = writers(fake)
    for i in range(3):
        await gmail.create_draft("ravi@example.com", f"Hi {i}", "Hello")
    assert len(fake.writes) == 3
    assert all(w["url"] == DRAFTS and "send" not in w["url"] for w in fake.writes)
    await http.aclose()


async def test_draft_401_retries_once_with_new_token():
    fake = FakeGoogle()
    gmail, _, http = writers(fake)
    fake.write_fail = [httpx.Response(401)]
    assert await gmail.create_draft("ravi@example.com", "Hi", "Hello") == "draft2"
    assert [w["auth"] for w in fake.writes] == ["Bearer at1", "Bearer at2"]
    await http.aclose()


async def test_draft_401_twice_stops():
    fake = FakeGoogle()
    gmail, _, http = writers(fake)
    fake.write_fail = [httpx.Response(401), httpx.Response(401)]
    with pytest.raises(GmailWriteError, match="token nahi maana"):
        await gmail.create_draft("ravi@example.com", "Hi", "Hello")
    assert len(fake.writes) == 2  # bas ek retry, loop nahi
    await http.aclose()


async def test_draft_403_insufficient_scope_message():
    fake = FakeGoogle()
    gmail, _, http = writers(fake)
    fake.write_fail = [httpx.Response(403, json=INSUFFICIENT)]
    with pytest.raises(GmailWriteError, match="chaaron box"):
        await gmail.create_draft("ravi@example.com", "Hi", "Hello")
    assert len(fake.writes) == 1  # 403 par retry nahi
    await http.aclose()


async def test_draft_network_error_says_check_drafts():
    def boom(req):
        if "drafts" in str(req.url):
            raise httpx.ConnectTimeout("slow")
        return fake.handler(req)

    fake = FakeGoogle()
    fake.refresh_scope = ALL4
    google, http = fake.oauth("rt-saved", write_enabled=True)
    http = httpx.AsyncClient(transport=httpx.MockTransport(boom))
    google._http = http
    with pytest.raises(GmailWriteError, match="Gmail Drafts dekh lo"):
        await GmailWriter(http, google).create_draft("ravi@example.com", "Hi", "Hello")
    await http.aclose()


async def test_draft_without_refresh_token():
    fake = FakeGoogle()
    google, http = fake.oauth("", write_enabled=True)
    with pytest.raises(GmailWriteError, match="GOOGLE_REFRESH_TOKEN"):
        await GmailWriter(http, google).create_draft("ravi@example.com", "Hi", "Hello")
    assert fake.writes == []
    await http.aclose()


# ---------- Calendar event ----------


async def test_event_body_no_guests_ist_and_send_updates_none():
    fake = FakeGoogle()
    _, cal, http = writers(fake)
    res = await cal.create_event(EID, "Test call", datetime(2026, 12, 24, 17, 0), 30, "Agenda")
    assert res.event_id == EID and res.already_existed is False
    [w] = fake.writes
    assert w["method"] == "POST" and w["url"].startswith(EVENTS)
    assert w["params"] == {"sendUpdates": "none"}
    body = w["json"]
    assert "attendees" not in body  # kabhi guests nahi
    assert body["id"] == EID and body["summary"] == "Test call" and body["description"] == "Agenda"
    assert body["start"] == {"dateTime": "2026-12-24T17:00:00+05:30", "timeZone": "Asia/Kolkata"}
    assert body["end"] == {"dateTime": "2026-12-24T17:30:00+05:30", "timeZone": "Asia/Kolkata"}
    await http.aclose()


def test_event_converts_utc_to_ist_and_skips_empty_description():
    start_utc = datetime(2026, 12, 24, 11, 30, tzinfo=timezone.utc)  # = 17:00 IST
    body = build_body(check_event(EID, "Call", start_utc, 60))
    assert body["start"]["dateTime"] == "2026-12-24T17:00:00+05:30"
    assert body["end"]["dateTime"] == "2026-12-24T18:00:00+05:30"
    assert "description" not in body and "attendees" not in body


async def test_event_409_duplicate_is_success():
    """Same id dobara = pehle ban chuka. 2 event nahi bante."""
    fake = FakeGoogle()
    _, cal, http = writers(fake)
    first = await cal.create_event(EID, "Call", datetime(2026, 12, 24, 17, 0), 30)
    again = await cal.create_event(EID, "Call", datetime(2026, 12, 24, 17, 0), 30)
    assert first.already_existed is False
    assert again.event_id == EID and again.already_existed is True
    assert fake.event_ids == {EID}
    await http.aclose()


@pytest.mark.parametrize("event_id", ["", "abc", "ABCDEFGHIJ", "wxyz12345", "abc-123-def", "x" * 1025])
def test_event_rejects_bad_id(event_id):
    with pytest.raises(CalendarWriteError, match="Event id"):
        check_event(event_id, "Call", datetime(2026, 12, 24, 17), 30)


@pytest.mark.parametrize("minutes", [0, 4, 481, 30.5, True, "30"])
def test_event_rejects_bad_duration(minutes):
    with pytest.raises(CalendarWriteError, match="Duration"):
        check_event(EID, "Call", datetime(2026, 12, 24, 17), minutes)


def test_event_duration_edges_ok():
    assert check_event(EID, "Call", datetime(2026, 12, 24, 17), 5).minutes == 5
    assert check_event(EID, "Call", datetime(2026, 12, 24, 17), 480).end == datetime(
        2026, 12, 25, 1, tzinfo=timezone(timedelta(hours=5, minutes=30)))


@pytest.mark.parametrize("title", ["", "  ", "Call\nX", "x" * 201])
def test_event_rejects_bad_title(title):
    with pytest.raises(CalendarWriteError):
        check_event(EID, title, datetime(2026, 12, 24, 17), 30)


def test_event_rejects_missing_time_and_long_description():
    with pytest.raises(CalendarWriteError, match="time"):
        check_event(EID, "Call", None, 30)
    with pytest.raises(CalendarWriteError, match="2000"):
        check_event(EID, "Call", datetime(2026, 12, 24, 17), 30, "x" * 2001)


async def test_event_401_retries_once():
    fake = FakeGoogle()
    _, cal, http = writers(fake)
    fake.write_fail = [httpx.Response(401)]
    res = await cal.create_event(EID, "Call", datetime(2026, 12, 24, 17), 30)
    assert res.event_id == EID
    assert [w["auth"] for w in fake.writes] == ["Bearer at1", "Bearer at2"]
    await http.aclose()


async def test_event_403_insufficient_scope_message():
    fake = FakeGoogle()
    _, cal, http = writers(fake)
    fake.write_fail = [httpx.Response(403, json=INSUFFICIENT)]
    with pytest.raises(CalendarWriteError, match="chaaron box"):
        await cal.create_event(EID, "Call", datetime(2026, 12, 24, 17), 30)
    await http.aclose()


async def test_event_other_error():
    fake = FakeGoogle()
    _, cal, http = writers(fake)
    fake.write_fail = [httpx.Response(500, json={"error": {"message": "backend"}})]
    with pytest.raises(CalendarWriteError, match="500"):
        await cal.create_event(EID, "Call", datetime(2026, 12, 24, 17), 30)
    await http.aclose()


def test_calendar_writer_has_no_delete_or_update():
    names = [n.lower() for n in dir(CalendarWriter) if not n.startswith("_")]
    assert names == ["create_event"]
    assert [n for n in dir(GmailWriter) if not n.startswith("_")] == ["create_draft"]


# ---------- writers chat se door ----------


def test_writers_not_in_chat_tools():
    """Writers kabhi chat graph ke tools nahi. 5B se main.py sirf _setup_write mein unhe banata hai
    (write path ke liye, flag on ho tabhi). LLM ko koi write tool bind nahi hota."""
    import inspect

    import app.graph.main_graph as main_graph
    import app.graph.tools as tools
    import app.main as main

    for mod in (tools, main_graph):
        src = inspect.getsource(mod)
        assert "GmailWriter" not in src and "CalendarWriter" not in src
        assert "gmail_write" not in src and "calendar_write" not in src
    main_src = inspect.getsource(main)
    setup_src = inspect.getsource(main._setup_write)
    assert main_src.count("GmailWriter") == setup_src.count("GmailWriter") > 0
    assert main_src.count("CalendarWriter") == setup_src.count("CalendarWriter") > 0
    # Writers tools ki list mein nahi jaate.
    assert "make_docs_tool" in main_src and "GmailWriter(" not in inspect.getsource(tools)