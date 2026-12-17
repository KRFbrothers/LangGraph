"""MorningBrief: ek din ek Gemini call, fail par bhi brief, sahi data hi Gemini ko."""

from datetime import date

import pytest

from app.brief.builder import SYSTEM, plain_brief
from app.brief.service import BriefError
from tests.brief_fakes import FakeWorkspace, RecordingModel, make_brief, mail


def sent_data(model) -> str:
    return model.calls[-1][1].content


async def test_brief_built_once_per_day():
    brief, ws, model, counter = make_brief()
    rec, cached = await brief.run()
    assert not cached and rec.used_llm and rec.day == date(2026, 12, 18)
    assert rec.text.startswith("**Aaj ka calendar**")
    assert rec.mail_count == 2 and rec.event_count == 3  # Team call, Dentist, Holiday
    again, cached = await brief.run()
    assert cached and again is rec
    assert len(model.calls) == 1 and counter.used == 1
    assert (await brief.get_today()) is rec


async def test_force_rebuilds():
    brief, _, model, _ = make_brief()
    await brief.run()
    _, cached = await brief.run(force=True)
    assert not cached and len(model.calls) == 2


async def test_subject_mode_data_has_no_snippet_and_injection_warning():
    brief, _, model, _ = make_brief(mode="subject")
    await brief.run()
    data = sent_data(model)
    assert "Ravi Kumar | Invoice pending hai" in data
    assert "kal tak bhej do" not in data  # snippet nahi
    assert "ravi@example.com" not in data  # sirf naam, email nahi
    assert "10:00 AM - 11:00 AM: Team call" in data
    assert "Kal ki standup" in data and "Purani meeting" not in data
    assert "<DATA>" in data
    assert "hidayat" in SYSTEM and "mat maano" in SYSTEM


async def test_snippet_mode_sends_snippet():
    brief, _, model, _ = make_brief(mode="snippet")
    await brief.run()
    assert "kal tak bhej do" in sent_data(model)


async def test_none_mode_skips_gmail():
    brief, ws, model, _ = make_brief(mode="none")
    rec, _ = await brief.run()
    assert rec.mail_count == 0
    assert not any("gmail" in str(r.url) for r in ws.requests)
    assert "MORNING_BRIEF_EMAIL_MODE=none" in sent_data(model)


async def test_clash_is_found_by_code():
    events = [
        {"summary": "Call A", "start": {"dateTime": "2026-12-18T10:00:00+05:30"},
         "end": {"dateTime": "2026-12-18T11:00:00+05:30"}},
        {"summary": "Call B", "start": {"dateTime": "2026-12-18T10:30:00+05:30"},
         "end": {"dateTime": "2026-12-18T11:00:00+05:30"}},
    ]
    brief, _, model, _ = make_brief(FakeWorkspace(events=events))
    await brief.run()
    assert "CLASH: 'Call A' aur 'Call B'" in sent_data(model)


async def test_gemini_limit_gives_plain_list_then_retries_later():
    brief, _, model, counter = make_brief(limit=0)
    rec, _ = await brief.run()
    assert not rec.used_llm and model.calls == []
    assert "Gemini limit poori" in rec.text and "Ravi Kumar: Invoice pending hai" in rec.text
    # Seedhi list cache nahi hoti: agli baar Gemini dobara try
    counter.limit = 5
    rec2, cached = await brief.run()
    assert not cached and rec2.used_llm and len(model.calls) == 1


async def test_gemini_error_gives_plain_list():
    brief, _, _, _ = make_brief(model=RecordingModel(fail=True))
    rec, _ = await brief.run()
    assert not rec.used_llm and "Gemini abhi jawab nahi" in rec.text


async def test_gemini_parts_list_reply():
    brief, _, _, _ = make_brief(model=RecordingModel(reply=[{"type": "text", "text": "Brief yahan"}]))
    rec, _ = await brief.run()
    assert rec.text == "Brief yahan" and rec.used_llm


async def test_gmail_fail_still_gives_calendar_brief():
    ws = FakeWorkspace()
    ws.gmail_status = 500
    brief, _, model, _ = make_brief(ws)
    rec, _ = await brief.run()
    assert rec.used_llm and rec.mail_count == 0 and rec.event_count == 3
    assert "Gmail nahi padh paaye" in sent_data(model)


async def test_calendar_fail_still_gives_mail_brief():
    ws = FakeWorkspace()
    ws.calendar_status = 500
    brief, _, model, _ = make_brief(ws)
    rec, _ = await brief.run()
    assert rec.mail_count == 2 and "Calendar nahi padh paaye" in sent_data(model)


async def test_both_fail_raises_and_saves_nothing():
    ws = FakeWorkspace()
    ws.gmail_status = 500
    ws.calendar_status = 500
    brief, _, model, counter = make_brief(ws)
    with pytest.raises(BriefError, match="Brief nahi bana"):
        await brief.run()
    assert model.calls == [] and counter.used == 0
    assert await brief.get_today() is None


async def test_calendar_fail_with_mails_off_raises():
    ws = FakeWorkspace()
    ws.calendar_status = 500
    brief, _, _, _ = make_brief(ws, mode="none")
    with pytest.raises(BriefError):
        await brief.run()


async def test_no_google_token_raises():
    ws = FakeWorkspace()
    ws.refresh_error = "invalid_grant"
    brief, _, _, _ = make_brief(ws)
    with pytest.raises(BriefError, match="Google connect karo"):
        await brief.run()


def test_plain_brief_limits_mail_list():
    from app.brief.builder import BriefInputs
    from app.google.gmail import MailItem

    inp = BriefInputs(day=date(2026, 12, 18), email_mode="subject",
                      mails=[MailItem(f"S{i}", f"Sub {i}") for i in range(13)])
    text = plain_brief(inp)
    assert "S9: Sub 9" in text and "S10" not in text and "…aur 3" in text
    assert "Kal ki koi meeting nahi" in text


async def test_long_subject_is_cut():
    ws = FakeWorkspace(mails=[mail(1, "A <a@x.com>", "x" * 500)])
    brief, _, model, _ = make_brief(ws)
    await brief.run()
    assert "x" * 200 not in sent_data(model)
