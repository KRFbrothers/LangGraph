"""Gmail aur Calendar readers: sirf zaroori data, sahi time, saaf errors."""

from datetime import date, datetime

import httpx
import pytest

from app.brief.clock import IST, brief_tz, today_in
from app.google.calendar import CalendarError, CalendarEvent, CalendarReader, find_clashes
from app.google.gmail import GmailError, GmailReader, sender_name
from tests.brief_fakes import NOW, FakeWorkspace, mail


def readers(ws):
    google, http = ws.oauth("rt-owner")
    return GmailReader(http, google), CalendarReader(http, google)


async def test_subject_mode_sends_only_sender_and_subject():
    ws = FakeWorkspace()
    gmail, _ = readers(ws)
    items = await gmail.recent_unread("subject")
    assert [(m.sender, m.subject, m.snippet) for m in items] == [
        ("Ravi Kumar", "Invoice pending hai", None),
        ("bank@example.com", "Statement ready", None),
    ]
    listing = ws.requests[0]
    assert "is:unread" in listing.url.params["q"] and "newer_than:1d" in listing.url.params["q"]
    get = ws.requests[1]
    # Pura mail kabhi nahi: sirf metadata, sirf From + Subject headers
    assert get.url.params["format"] == "metadata"
    assert get.url.params.get_list("metadataHeaders") == ["From", "Subject"]


async def test_snippet_mode_adds_short_snippet():
    ws = FakeWorkspace(mails=[mail(1, "A <a@x.com>", "Hi", "word " * 100)])
    gmail, _ = readers(ws)
    (item,) = await gmail.recent_unread("snippet")
    assert item.snippet and len(item.snippet) <= 160


async def test_none_mode_never_calls_gmail():
    ws = FakeWorkspace()
    gmail, _ = readers(ws)
    assert await gmail.recent_unread("none") == []
    assert ws.requests == [] and ws.refresh_count == 0


async def test_gmail_api_disabled_message():
    ws = FakeWorkspace()
    ws.gmail_status = 403
    ws.gmail_body = {"error": {"message": "Gmail API has not been used in project 1 before or it is disabled"}}
    gmail, _ = readers(ws)
    with pytest.raises(GmailError, match="Enable"):
        await gmail.recent_unread("subject")


async def test_revoked_refresh_token_becomes_gmail_error():
    ws = FakeWorkspace()
    ws.refresh_error = "invalid_grant"
    gmail, _ = readers(ws)
    with pytest.raises(GmailError, match="Google connect karo"):
        await gmail.recent_unread("subject")


def test_sender_name():
    assert sender_name('"Ravi K" <r@x.com>') == "Ravi K"
    assert sender_name("r@x.com") == "r@x.com"
    assert sender_name("") == "(pata nahi)"


async def test_calendar_ist_times_all_day_and_cancelled():
    ws = FakeWorkspace()
    _, cal = readers(ws)
    events = await cal.events(date(2026, 12, 18), 2, IST)
    titles = [e.title for e in events]
    assert "Purani meeting" not in titles  # cancelled
    team = events[0]
    assert team.title == "Team call" and team.start.hour == 10 and team.start.minute == 0
    holiday = next(e for e in events if e.title == "Holiday")
    assert holiday.all_day and holiday.day == date(2026, 12, 18)
    params = ws.requests[0].url.params
    assert params["timeMin"] == "2026-12-18T00:00:00+05:30"
    assert params["timeMax"] == "2026-12-20T00:00:00+05:30"
    assert params["singleEvents"] == "true"


async def test_calendar_error():
    ws = FakeWorkspace()
    ws.calendar_status = 500
    _, cal = readers(ws)
    with pytest.raises(CalendarError):
        await cal.events(date(2026, 12, 18), 2, IST)


def test_find_clashes():
    d = date(2026, 12, 18)

    def ev(t, h1, m1, h2, m2):
        return CalendarEvent(t, d, datetime(2026, 12, 18, h1, m1, tzinfo=IST),
                             datetime(2026, 12, 18, h2, m2, tzinfo=IST))

    a, b, c = ev("A", 10, 0, 11, 0), ev("B", 10, 30, 11, 30), ev("C", 11, 30, 12, 0)
    allday = CalendarEvent("Holiday", d, None, None)
    assert [(x.title, y.title) for x, y in find_clashes([c, allday, b, a])] == [("A", "B")]


def test_today_is_india_date_not_utc():
    assert today_in(IST, NOW) == date(2026, 12, 18)
    assert brief_tz("Asia/Kolkata").utcoffset(datetime(2026, 1, 1)).total_seconds() == 19800
    assert brief_tz("No/Such_Zone") is not None


async def test_network_error_is_friendly():
    ws = FakeWorkspace()
    google, _ = ws.oauth("rt-owner")

    def boom(req):
        if "oauth2" in str(req.url):
            return ws.handler(req)
        raise httpx.ConnectError("down")

    http = httpx.AsyncClient(transport=httpx.MockTransport(boom))
    google._http = http
    with pytest.raises(GmailError, match="pahunch nahi"):
        await GmailReader(http, google).recent_unread("subject")
