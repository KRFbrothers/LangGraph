"""Follow-ups (tumhara bheja mail, jawab nahi) aur brief mein tasks."""

from datetime import timedelta

from app.brief.builder import plain_brief
from app.google.gmail import GmailReader
from app.tasks.store import InMemoryTaskStore
from tests.brief_fakes import NOW, FakeWorkspace, RecordingModel, make_brief, tmsg

ME = "Fareed <owner@example.com>"


def days_ago(n, hours=0):
    return NOW - timedelta(days=n, hours=hours)


def threads():
    return {
        # 5 din se jawab nahi -> follow-up
        "t1": [tmsg(ME, "Ravi Kumar <ravi@example.com>", "Quote bhejo", days_ago(5))],
        # Ravi ne jawab de diya -> nahi
        "t2": [tmsg(ME, "Ravi <ravi@example.com>", "Meeting?", days_ago(6)),
               tmsg("Ravi <ravi@example.com>", ME, "Re: Meeting?", days_ago(4), labels=("INBOX",))],
        # Sirf 1 din purana -> nahi
        "t3": [tmsg(ME, "Asha <asha@example.com>", "Kal ka plan", days_ago(1))],
        # Khud ko bheja -> nahi
        "t4": [tmsg(ME, "owner@example.com", "Note to self", days_ago(8))],
        # no-reply pata -> nahi
        "t5": [tmsg(ME, "Support <noreply@shop.example>", "Order", days_ago(7))],
        # Jawab aaya, phir maine dobara likha 3 din pehle, aur ek draft -> follow-up (3 din)
        "t6": [tmsg("Neha <neha@example.com>", ME, "Docs", days_ago(9), labels=("INBOX",)),
               tmsg(ME, "Neha <neha@example.com>", "Re: Docs", days_ago(3, hours=1)),
               tmsg(ME, "Neha <neha@example.com>", "Re: Docs", days_ago(0), labels=("DRAFT",))],
    }


async def test_awaiting_reply_picks_right_threads():
    ws = FakeWorkspace(threads=threads())
    google, http = ws.oauth("rt-owner")
    found = await GmailReader(http, google).awaiting_reply(3, now=NOW)
    assert [(f.to, f.subject, f.days) for f in found] == [
        ("Ravi Kumar", "Quote bhejo", 5), ("Neha", "Re: Docs", 3)]
    listing = next(r for r in ws.requests if r.url.path.endswith("/messages"))
    assert "in:sent" in listing.url.params["q"] and "older_than:3d" in listing.url.params["q"]
    thread_req = next(r for r in ws.requests if "/threads/" in r.url.path)
    assert thread_req.url.params["format"] == "metadata"  # body kabhi nahi


async def test_awaiting_reply_max_and_off():
    ws = FakeWorkspace(threads=threads())
    google, http = ws.oauth("rt-owner")
    reader = GmailReader(http, google)
    assert len(await reader.awaiting_reply(3, max_items=1, now=NOW)) == 1
    assert await reader.awaiting_reply(0, now=NOW) == []


async def test_brief_has_tasks_and_followups():
    tasks = InMemoryTaskStore()
    await tasks.add_task("Bijli ka bill bharna")
    done = await tasks.add_task("Purana kaam")
    await tasks.mark_done(done.id)
    brief, ws, model, _ = make_brief(FakeWorkspace(threads=threads()), tasks=tasks)
    rec, _ = await brief.run()
    data = model.calls[-1][1].content
    assert "- #1 Bijli ka bill bharna" in data and "Purana kaam" not in data
    assert "Ravi Kumar | Quote bhejo | 5 din" in data
    assert "ravi@example.com" not in data  # sirf naam
    assert "Aaj ke tasks" in model.calls[-1][0].content
    assert rec.used_llm


async def test_none_mode_skips_followups():
    brief, ws, model, _ = make_brief(FakeWorkspace(threads=threads()), mode="none")
    await brief.run()
    assert not any("gmail" in str(r.url) for r in ws.requests)
    assert "Follow-up band hain" in model.calls[-1][1].content


async def test_followup_days_zero_is_off():
    brief, ws, model, _ = make_brief(FakeWorkspace(threads=threads()), followup_days=0)
    await brief.run()
    assert not any("/threads/" in str(r.url) for r in ws.requests)
    assert "MORNING_BRIEF_FOLLOWUP_DAYS=0" in model.calls[-1][1].content


async def test_tasks_error_does_not_break_brief():
    class Broken(InMemoryTaskStore):
        async def open_tasks(self, limit=50):
            raise RuntimeError("db down")

    brief, _, model, _ = make_brief(tasks=Broken())
    rec, _ = await brief.run()
    assert rec.used_llm and "Tasks nahi padh paaye" in model.calls[-1][1].content


async def test_plain_brief_has_new_sections():
    tasks = InMemoryTaskStore()
    await tasks.add_task("Gas booking")
    brief, _, _, _ = make_brief(FakeWorkspace(threads=threads()), tasks=tasks, limit=0,
                                model=RecordingModel())
    rec, _ = await brief.run()
    assert "**Aaj ke tasks**\n- #1 Gas booking" in rec.text
    assert "- Ravi Kumar: Quote bhejo (5 din)" in rec.text


def test_plain_brief_many_tasks():
    from datetime import date

    from app.brief.builder import BriefInputs
    from app.tasks.store import TaskItem

    inp = BriefInputs(day=date(2026, 12, 18), email_mode="subject",
                      tasks=[TaskItem(i, f"kaam {i}") for i in range(1, 14)])
    text = plain_brief(inp)
    assert "#10 kaam 10" in text and "#11" not in text and "…aur 3" in text
