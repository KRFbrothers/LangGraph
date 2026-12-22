"""Telegram bot: sirf owner, secret check, chat, commands, brief. Asli Telegram nahi (nakli API)."""

from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest
from pydantic import SecretStr
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from app.graph.main_graph import about_prompt, build_graph
from app.graph.state import Context
from app.llm.rate_limit import InMemoryDailyCounter
from app.main import _setup_telegram, create_app
from app.tasks.commands import TaskCommands
from app.tasks.store import InMemoryTaskStore
from app.telegram.api import TelegramAPI, TelegramError, webhook_secret
from app.telegram.bot import HELP_TEXT, TelegramBot, normalize_command, owner_id_of
from app.telegram.format import sources_text, split_text, to_html
from tests.brief_fakes import FakeWorkspace, make_brief
from tests.conftest import fake_model

TOKEN = "123456:ABC-fake-token"
OWNER = 777
STRANGER = 999
KEY = {"X-API-Key": "test-key"}
HOOK = "/v1/telegram/webhook"
BASE = "https://agent.example.run.app"


class FakeTelegram:
    """api.telegram.org ki jagah. Har call yaad rakhta hai."""

    def __init__(self, *, html_fails=False, send_status=200, down=False):
        self.calls: list[tuple[str, dict]] = []
        self.html_fails = html_fails
        self.send_status = send_status
        self.down = down
        self.webhook_url = ""

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("boom " + str(request.url))
        assert request.url.host == "api.telegram.org"
        assert request.url.path.startswith(f"/bot{TOKEN}/")
        method = request.url.path.rsplit("/", 1)[-1]
        body = json.loads(request.content or b"{}")
        self.calls.append((method, body))
        if method == "getMe":
            return httpx.Response(200, json={"ok": True, "result": {"id": 1, "username": "fareed_agent_bot"}})
        if method == "setWebhook":
            self.webhook_url = body["url"]
            return httpx.Response(200, json={"ok": True, "result": True})
        if method == "getWebhookInfo":
            return httpx.Response(200, json={"ok": True, "result": {
                "url": self.webhook_url, "pending_update_count": 0}})
        if method == "sendMessage":
            if self.send_status != 200:
                return httpx.Response(self.send_status, json={
                    "ok": False, "description": f"Forbidden: bot{TOKEN} blocked"})
            if self.html_fails and body.get("parse_mode") == "HTML":
                return httpx.Response(400, json={"ok": False, "description": "Bad Request: can't parse entities"})
        return httpx.Response(200, json={"ok": True, "result": True})

    def sent(self) -> list[dict]:
        return [b for m, b in self.calls if m == "sendMessage"]

    def sent_texts(self) -> list[str]:
        return [b["text"] for b in self.sent()]


def make_bot(tg: FakeTelegram, owner=OWNER, **kw) -> TelegramBot:
    http = httpx.AsyncClient(transport=httpx.MockTransport(tg.handler))
    return TelegramBot(TelegramAPI(TOKEN, http), owner, webhook_secret(TOKEN), typing_every=0.01, **kw)


def update(text="hi", *, uid=1, sender=OWNER, chat_type="private", **extra):
    msg = {"message_id": uid, "from": {"id": sender, "is_bot": False},
           "chat": {"id": sender, "type": chat_type}, **extra}
    if text is not None:
        msg["text"] = text
    return {"update_id": uid, "message": msg}


def chat_graph(*replies, tasks=None):
    return build_graph(
        fake_model(*replies), InMemoryDailyCounter(limit=10), checkpointer=InMemorySaver(),
        store=InMemoryStore(), task_commands=TaskCommands(tasks) if tasks is not None else None,
    )


@pytest.fixture
def client(settings):
    def _make(tg=None, graph=None, brief=None, owner=OWNER, **kw):
        tg = tg or FakeTelegram()
        bot = make_bot(tg, owner=owner)
        app = create_app(settings=settings, graph=graph or chat_graph("Namaste Fareed"),
                         brief=brief, telegram=bot, **kw)
        return TestClient(app, base_url=BASE), tg, bot
    return _make


def post(c, bot, upd, secret=None):
    return c.post(HOOK, json=upd, headers={"X-Telegram-Bot-Api-Secret-Token": secret or bot.secret})


# ---------- formatting ----------

def test_to_html_escapes_and_formats():
    out = to_html("**Aaj** <script> & `x<1`\n* pehla\n- doosra\n### Heading\n```\na<b\n```")
    assert "<b>Aaj</b>" in out and "&lt;script&gt; &amp;" in out
    assert "<code>x&lt;1</code>" in out
    assert "• pehla" in out and "• doosra" in out and "<b>Heading</b>" in out
    assert "<pre>a&lt;b</pre>" in out
    assert "<script>" not in out


def test_split_text_respects_limit():
    text = "\n\n".join(["a" * 1000] * 9)
    parts = split_text(text, limit=3500)
    assert len(parts) == 3 and all(len(p) <= 3500 for p in parts)
    assert "".join(parts).replace("\n", "") == "a" * 9000
    assert split_text("x" * 8000, limit=3500) == ["x" * 3500, "x" * 3500, "x" * 1000]
    assert split_text("   ") == []


def test_sources_text():
    assert sources_text([]) == ""
    out = sources_text([{"kind": "pdf", "filename": "r.pdf", "page": 2},
                        {"kind": "web", "title": "Site", "url": "https://e.com"}])
    assert "- r.pdf, page 2" in out and "- Site: https://e.com" in out


def test_small_helpers():
    assert owner_id_of(" 123 ") == 123 and owner_id_of("") is None and owner_id_of("abc") is None
    assert normalize_command("/Task@MeraBot  doodh lana") == "/task doodh lana"
    assert normalize_command("/tasks@MeraBot") == "/tasks"
    assert normalize_command("hello") == "hello"
    s = webhook_secret(TOKEN)
    assert len(s) == 64 and s.isalnum() and TOKEN not in s
    assert webhook_secret("other:token") != s


# ---------- webhook security ----------

def test_webhook_needs_secret(client):
    c, tg, bot = client()
    with c:
        assert c.post(HOOK, json=update()).status_code == 401
        assert post(c, bot, update(), secret="wrong").status_code == 401
    assert tg.calls == []


def test_webhook_off_without_bot(settings, make_graph):
    graph, _ = make_graph("x")
    with TestClient(create_app(settings=settings, graph=graph)) as c:
        r = c.post(HOOK, json=update(), headers={"X-Telegram-Bot-Api-Secret-Token": "anything"})
        assert r.status_code == 401
        assert c.get("/v1/telegram/status", headers=KEY).json()["enabled"] is False
        assert c.post("/v1/telegram/connect", headers=KEY).status_code == 503


def test_stranger_is_ignored(client):
    c, tg, bot = client(graph=chat_graph())  # model ke paas jawab nahi: chala to fail
    with c:
        r = post(c, bot, update("hi", sender=STRANGER))
        assert r.status_code == 200 and r.json()["result"] == "ignored"
    assert tg.sent() == []


def test_owner_group_chat_is_ignored(client):
    c, tg, bot = client(graph=chat_graph())
    with c:
        r = post(c, bot, update("hi", chat_type="group"))
        assert r.json()["result"] == "ignored"
    assert tg.sent() == []


def test_setup_mode_tells_id_only(client):
    c, tg, bot = client(graph=chat_graph(), owner=None)
    with c:
        r = post(c, bot, update("hi", sender=STRANGER))
        assert r.json()["result"] == "setup"
    texts = tg.sent_texts()
    assert len(texts) == 1 and f"user ID: {STRANGER}" in texts[0]
    assert tg.sent()[0]["chat_id"] == STRANGER


# ---------- chat ----------

def test_owner_chat_runs_graph(client):
    graph = chat_graph("**Namaste** Fareed", "Doosra jawab")
    c, tg, bot = client(graph=graph)
    with c:
        r = post(c, bot, update("hello", uid=10))
        assert r.status_code == 200 and r.json()["result"] == "answered"
        sent = tg.sent()
        assert sent[-1]["chat_id"] == OWNER and sent[-1]["parse_mode"] == "HTML"
        assert sent[-1]["text"] == "<b>Namaste</b> Fareed"
        assert any(m == "sendChatAction" for m, _ in tg.calls)
        # Telegram ne wahi update dobara bheja: dobara jawab nahi
        assert post(c, bot, update("hello", uid=10)).json()["result"] == "duplicate"
        post(c, bot, update("aur?", uid=11))
    assert len(tg.sent()) == 2 and tg.sent_texts()[-1] == "Doosra jawab"
    state = graph.get_state({"configurable": {"thread_id": f"telegram-{OWNER}"}})
    assert state.values["client"] == "telegram"
    assert [m.content for m in state.values["messages"] if m.type == "human"] == ["hello", "aur?"]


def test_task_commands_work(client):
    tasks = InMemoryTaskStore()
    c, tg, bot = client(graph=chat_graph(tasks=tasks))  # model ke bina: Gemini nahi
    with c:
        post(c, bot, update("/task@fareed_agent_bot Gas booking", uid=1))
        post(c, bot, update("/tasks", uid=2))
        post(c, bot, update("/done 1", uid=3))
    texts = tg.sent_texts()
    assert "#1 Gas booking" in texts[0] and "#1 Gas booking" in texts[1]
    assert tasks.tasks[1].done


def test_help_and_id_skip_graph(client):
    c, tg, bot = client(graph=chat_graph())
    with c:
        post(c, bot, update("/start", uid=1))
        post(c, bot, update("/id", uid=2))
    texts = tg.sent_texts()
    assert texts[0] == to_html(HELP_TEXT) and str(OWNER) in texts[1]


def test_non_text_message(client):
    c, tg, bot = client(graph=chat_graph())
    with c:
        r = post(c, bot, update(None, photo=[{"file_id": "x"}]))
        assert r.json()["result"] == "not_text"
    assert "sirf text" in tg.sent_texts()[0]


def test_graph_error_gives_friendly_reply(client):
    class Broken:
        async def astream(self, *a, **k):
            raise RuntimeError("db down")
            yield  # async generator banane ke liye

    c, tg, bot = client()
    with c:
        c.app.state.graph = Broken()
        r = post(c, bot, update("hi"))
        assert r.status_code == 200
    assert "Kuch galat ho gaya" in tg.sent_texts()[0]
    # Kis message par aur kis type ka error, dono dikhte hain (logs dhoondhne mein madad).
    assert '"hi" ka jawab nahi bana (error: RuntimeError)' in tg.sent_texts()[0]
    assert "db down" not in tg.sent_texts()[0]  # andar ki detail user ko nahi


def test_bare_task_gives_only_hint(client):
    """Fareed ka live case: chat ke baad akela /task -> sirf hint, ek hi jawab."""
    tasks = InMemoryTaskStore()
    c, tg, bot = client(graph=chat_graph("Hi!", "Main madad karta hoon", tasks=tasks))
    with c:
        post(c, bot, update("Hi", uid=1))
        post(c, bot, update("Tell me something about you", uid=2))
        post(c, bot, update("/task", uid=3))
        post(c, bot, update("/task", uid=3))  # Telegram ne dobara bheja
    texts = tg.sent_texts()
    assert len(texts) == 3
    assert texts[2].startswith("Task ka kaam bhi likho")
    assert not any("galat" in t for t in texts)


def test_slow_answer_is_stopped_and_next_message_works(client):
    class Slow:
        def __init__(self):
            self.calls = 0

        async def astream(self, *a, **k):
            self.calls += 1
            if self.calls == 1:
                await asyncio.sleep(5)
            yield "values", {"messages": [AIMessage(content="jaldi wala jawab")]}

    c, tg, bot = client()
    bot._answer_timeout = 0.2
    with c:
        c.app.state.graph = Slow()
        post(c, bot, update("pehla", uid=1))
        post(c, bot, update("doosra", uid=2))
    texts = tg.sent_texts()
    assert "bahut der" in texts[0]
    assert texts[1] == "jaldi wala jawab"


def test_slow_gemini_after_search_sends_links(client, caplog):
    """Fareed ka live case: /web par search ho gaya, par Gemini late -> links bhejo."""
    from app.graph.research import Researcher
    from tests.fakes import FakeWeb

    class SlowModel(GenericFakeChatModel):
        async def _agenerate(self, *a, **k):
            await asyncio.sleep(5)
            return await super()._agenerate(*a, **k)

    graph = build_graph(
        SlowModel(messages=iter([AIMessage(content="late")])), InMemoryDailyCounter(limit=10),
        checkpointer=InMemorySaver(), store=InMemoryStore(), researcher=Researcher(None, FakeWeb()),
    )
    c, tg, bot = client(graph=graph)
    bot._answer_timeout = 0.5
    caplog.set_level(logging.INFO)
    with c:
        post(c, bot, update("/web aaj India mein kya khabar hai", uid=1))
    text = tg.sent_texts()[0]
    assert "search mein ye mila" in text
    assert "https://example.com/news" in text
    # Logs batate hain kaunse steps poore hue (Gemini wala chat step nahi).
    assert "research" in caplog.text and "Poore hue steps" in caplog.text


def test_slow_without_search_gives_plain_slow_text(client):
    class SlowModel(GenericFakeChatModel):
        async def _agenerate(self, *a, **k):
            await asyncio.sleep(5)
            return await super()._agenerate(*a, **k)

    graph = build_graph(
        SlowModel(messages=iter([AIMessage(content="late")])), InMemoryDailyCounter(limit=10),
        checkpointer=InMemorySaver(), store=InMemoryStore(),
    )
    c, tg, bot = client(graph=graph)
    bot._answer_timeout = 0.5
    with c:
        post(c, bot, update("kuch bhi", uid=1))
    assert "bahut der" in tg.sent_texts()[0]
    assert "Sources" not in tg.sent_texts()[0]


def test_old_sources_not_sent_on_timeout(client):
    """Pichhle sawaal ke links checkpoint mein hain; naye sawaal ke timeout par wo nahi jaane chahiye."""
    from app.telegram.bot import SLOW_TEXT

    class Graph:
        async def astream(self, *a, **k):
            # values mein purane sources hain, par is run ke kisi node ne sources nahi diye.
            yield "values", {"messages": [], "sources": [{"kind": "web", "url": "https://old.example"}]}
            yield "updates", {"load_context": {"user_context": {}}}
            await asyncio.sleep(5)

    c, tg, bot = client()
    bot._answer_timeout = 0.3
    with c:
        c.app.state.graph = Graph()
        post(c, bot, update("naya sawaal", uid=1))
    assert tg.sent_texts()[0] == SLOW_TEXT


def test_web_answer_still_has_sources(client):
    from app.graph.research import Researcher
    from tests.fakes import FakeWeb

    graph = build_graph(
        fake_model("Aaj ki khabar (source: https://example.com/news)"), InMemoryDailyCounter(limit=10),
        checkpointer=InMemorySaver(), store=InMemoryStore(), researcher=Researcher(None, FakeWeb()),
    )
    c, tg, bot = client(graph=graph)
    with c:
        post(c, bot, update("aaj India mein kya khabar hai", uid=1))
    text = tg.sent_texts()[0]
    assert text.startswith("Aaj ki khabar")
    assert "Sources:" in text and "https://example.com/news" in text


def test_gemini_error_after_search_sends_links(client):
    """Fareed ka live case (19 Dec): /web par search hua, phir Gemini ne GoogleAPIError diya."""
    from app.graph.research import Researcher
    from tests.fakes import FakeWeb

    class BrokenModel(GenericFakeChatModel):
        async def _agenerate(self, *a, **k):
            raise RuntimeError("503 UNAVAILABLE")

    graph = build_graph(
        BrokenModel(messages=iter([])), InMemoryDailyCounter(limit=10),
        checkpointer=InMemorySaver(), store=InMemoryStore(), researcher=Researcher(None, FakeWeb()),
    )
    c, tg, bot = client(graph=graph)
    with c:
        post(c, bot, update("/web india ki khabar", uid=1))
    text = tg.sent_texts()[0]
    assert "Gemini abhi jawab nahi likh paaya (error: RuntimeError)" in text
    assert "https://example.com/news" in text
    assert "503" not in text  # andar ki detail sirf logs mein


def test_bare_web_command_gives_hint_without_gemini(client):
    from app.graph.research import Researcher
    from tests.fakes import FakeWeb

    counter = InMemoryDailyCounter(limit=10)
    web = FakeWeb()
    graph = build_graph(
        fake_model("ye nahi aana chahiye"), counter, checkpointer=InMemorySaver(),
        store=InMemoryStore(), researcher=Researcher(None, web),
    )
    c, tg, bot = client(graph=graph)
    with c:
        post(c, bot, update("/web", uid=1))
    assert tg.sent_texts()[0] == "/web ke baad sawaal bhi likho, jaise: /web aaj India ki khabar"
    assert counter.used == 0 and web.queries == []


def test_hi_after_failed_question_is_answered_alone(client):
    """Atka hua sawaal (timeout/error) agle 'Hi' ke saath Gemini ko nahi jaata."""
    from tests.fakes import ScriptedChatModel

    calls = {"n": 0}

    class FirstFails(ScriptedChatModel):
        async def _agenerate(self, messages, *a, **k):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("boom")
            return await super()._agenerate(messages, *a, **k)

    model = FirstFails(replies=[AIMessage(content="Hi! Haan batao")], seen=[])
    graph = build_graph(model, InMemoryDailyCounter(limit=10), checkpointer=InMemorySaver(),
                        store=InMemoryStore())
    c, tg, bot = client(graph=graph)
    with c:
        post(c, bot, update("aaj ki khabar", uid=1))
        post(c, bot, update("Hi", uid=2))
    assert tg.sent_texts()[1] == "Hi! Haan batao"
    humans = [m.content for m in model.seen[-1] if isinstance(m, HumanMessage)]
    assert humans == ["Hi"]


def test_help_lists_search_commands():
    from app.graph.router import COMMANDS
    from app.telegram.api import BOT_COMMANDS

    for cmd in ("/web", "/pdf", "/dono"):
        assert cmd in HELP_TEXT
        assert cmd in COMMANDS  # menu wala command router bhi samajhta hai
        assert cmd[1:] in {c for c, _ in BOT_COMMANDS}
    # Telegram: command chhote akshar/underscore, description 3-256 akshar
    for c, d in BOT_COMMANDS:
        assert c.islower() and 3 <= len(d) <= 256


def test_about_prompt_lists_only_what_is_on():
    full = about_prompt(docs_on=True, web_on=True, commands_on=True, brief_on=True)
    for word in ("PDFs", "internet", "yaad rakho", "/task", "/tasks", "/done", "/notes", "/brief"):
        assert word in full
    bare = about_prompt(docs_on=False, web_on=False, commands_on=False, brief_on=False)
    for word in ("PDFs", "internet", "/task", "/brief"):
        assert word not in bare
    assert "yaad rakho" in bare


def test_kya_kar_sakte_ho_prompt_reaches_model():
    seen = []

    class Recording(GenericFakeChatModel):
        async def _agenerate(self, messages, *a, **k):
            seen.append(messages[0].content)
            return await super()._agenerate(messages, *a, **k)

    model = Recording(messages=iter([AIMessage(content="ok")]))
    graph = build_graph(
        model, InMemoryDailyCounter(limit=10), checkpointer=InMemorySaver(), store=InMemoryStore(),
        task_commands=TaskCommands(InMemoryTaskStore()), brief_on=True,
    )
    asyncio.run(graph.ainvoke({"messages": [HumanMessage(content="Kya kya kar sakte ho")]},
                              {"configurable": {"thread_id": "t"}}, context=Context()))
    assert "/task" in seen[0] and "/brief" in seen[0]


def test_db_pool_checks_connections(settings):
    from psycopg_pool import AsyncConnectionPool

    from app.db.pool import make_pool

    pool = make_pool(settings)
    assert pool._check is AsyncConnectionPool.check_connection


def test_html_fallback_to_plain(client):
    tg = FakeTelegram(html_fails=True)
    c, tg, bot = client(tg=tg, graph=chat_graph("a < b **x"))
    with c:
        post(c, bot, update("hi"))
    plain = [b for b in tg.sent() if "parse_mode" not in b]
    assert plain and plain[0]["text"] == "a < b **x"


def test_long_answer_is_split(client):
    long = "\n\n".join(["shabd " * 150] * 8)  # ~7200 akshar
    c, tg, bot = client(graph=chat_graph(long))
    with c:
        post(c, bot, update("lamba jawab do"))
    assert len(tg.sent()) >= 2 and all(len(t) <= 4096 for t in tg.sent_texts())


def test_send_failure_still_200_and_no_token_in_logs(client, caplog):
    tg = FakeTelegram(send_status=403)
    c, tg, bot = client(tg=tg)
    caplog.set_level(logging.DEBUG)
    with c:
        r = post(c, bot, update("hi"))
        assert r.status_code == 200 and r.json()["result"] == "send_failed"
    assert TOKEN not in caplog.text
    assert "<token>" in caplog.text  # Telegram ke error mein token tha, hata diya


async def test_network_error_has_no_token():
    tg = FakeTelegram(down=True)
    bot = make_bot(tg)
    with pytest.raises(TelegramError) as exc:
        await bot.api.get_me()
    assert TOKEN not in str(exc.value) and exc.value.__cause__ is None
    assert exc.value.__suppress_context__


# ---------- connect + status ----------

def test_connect_sets_webhook_and_commands(client):
    c, tg, bot = client()
    with c:
        assert c.post("/v1/telegram/connect").status_code == 401
        r = c.post("/v1/telegram/connect", headers=KEY)
        assert r.status_code == 200, r.text
        body = r.json()
    assert body["bot_username"] == "fareed_agent_bot" and body["test_message_sent"] is True
    hook = dict(tg.calls)["setWebhook"]
    assert hook["url"] == f"{BASE}/v1/telegram/webhook"
    assert hook["secret_token"] == bot.secret and hook["allowed_updates"] == ["message", "callback_query"]
    cmds = [x["command"] for x in dict(tg.calls)["setMyCommands"]["commands"]]
    assert {"web", "pdf", "dono", "task", "tasks", "done", "note", "notes", "brief"} <= set(cmds)
    assert tg.sent()[-1]["chat_id"] == OWNER
    with c:
        s = c.get("/v1/telegram/status", headers=KEY).json()
    assert s["enabled"] and s["owner_set"] and s["webhook_ok"] and s["send_brief"]


def test_connect_without_owner_or_start(client):
    c, tg, bot = client(owner=None)
    with c:
        body = c.post("/v1/telegram/connect", headers=KEY).json()
        assert body["test_message_sent"] is False and "TELEGRAM_OWNER_ID" in body["note"]
        s = c.get("/v1/telegram/status", headers=KEY).json()
        assert s["owner_set"] is False and s["send_brief"] is False
    c2, tg2, _ = client(tg=FakeTelegram(send_status=403))
    with c2:
        body = c2.post("/v1/telegram/connect", headers=KEY).json()
    assert body["ok"] and body["test_message_sent"] is False and "Start" in body["note"]
    assert TOKEN not in body["note"]


def test_connect_telegram_down(client):
    c, _, _ = client(tg=FakeTelegram(down=True))
    with c:
        r = c.post("/v1/telegram/connect", headers=KEY)
        assert r.status_code == 502 and TOKEN not in r.text
        s = c.get("/v1/telegram/status", headers=KEY).json()
        assert s["enabled"] and "baat nahi hui" in s["reason"]


# ---------- brief ----------

def test_brief_command(client):
    brief = make_brief(FakeWorkspace())[0]
    c, tg, bot = client(brief=brief, graph=chat_graph())
    with c:
        post(c, bot, update("/brief", uid=1))
        post(c, bot, update("/brief", uid=2))  # doosri baar DB wala, Gemini nahi
    texts = tg.sent_texts()
    assert len(texts) == 2 and "<b>Aaj ka calendar</b>" in texts[0] and texts[0] == texts[1]


def test_brief_command_when_off(client):
    c, tg, bot = client(graph=chat_graph())
    with c:
        post(c, bot, update("/brief"))
    assert "band" in tg.sent_texts()[0]


class FakeVerify:
    def __call__(self, token, audiences):
        if token != "good-oidc":
            raise ValueError("bad")
        return {"email": "sa@proj.iam.gserviceaccount.com", "email_verified": True}


def test_scheduler_brief_goes_to_telegram(client):
    from app.brief.scheduler_auth import SchedulerAuth

    brief = make_brief(FakeWorkspace())[0]
    sched = SchedulerAuth("sa@proj.iam.gserviceaccount.com", verify=FakeVerify())
    c, tg, bot = client(brief=brief, scheduler_auth=sched)
    with c:
        # Test page ka button (owner): Telegram par nahi
        r = c.post("/v1/jobs/morning-brief", headers=KEY).json()
        assert r["telegram_sent"] is None and tg.sent() == []
        # Scheduler: brief Telegram par jaata hai (cached ho to bhi)
        r = c.post("/v1/jobs/morning-brief", headers={"Authorization": "Bearer good-oidc"}).json()
        assert r["cached"] is True and r["telegram_sent"] is True
    text = tg.sent_texts()[0]
    assert text.startswith("<b>Subah ka brief (2026-12-18)</b>") and tg.sent()[0]["chat_id"] == OWNER


def test_scheduler_brief_telegram_fail_is_ok(client):
    from app.brief.scheduler_auth import SchedulerAuth

    brief = make_brief(FakeWorkspace())[0]
    sched = SchedulerAuth("sa@proj.iam.gserviceaccount.com", verify=FakeVerify())
    c, tg, bot = client(tg=FakeTelegram(send_status=403), brief=brief, scheduler_auth=sched)
    with c:
        r = c.post("/v1/jobs/morning-brief", headers={"Authorization": "Bearer good-oidc"})
        assert r.status_code == 200 and r.json()["telegram_sent"] is False


def test_scheduler_brief_not_sent_when_switched_off(settings):
    from app.brief.scheduler_auth import SchedulerAuth

    tg = FakeTelegram()
    bot = make_bot(tg, send_brief=False)
    brief = make_brief(FakeWorkspace())[0]
    sched = SchedulerAuth("sa@proj.iam.gserviceaccount.com", verify=FakeVerify())
    app = create_app(settings=settings, graph=chat_graph(), brief=brief, scheduler_auth=sched, telegram=bot)
    with TestClient(app, base_url=BASE) as c:
        r = c.post("/v1/jobs/morning-brief", headers={"Authorization": "Bearer good-oidc"}).json()
    assert r["telegram_sent"] is None and tg.sent() == []


# ---------- setup from settings ----------

def test_setup_telegram_from_settings(settings):
    http = httpx.AsyncClient()
    assert _setup_telegram(settings, http) is None  # token nahi = band
    s = settings.model_copy(update={"telegram_bot_token": SecretStr(TOKEN), "telegram_owner_id": " 777 "})
    bot = _setup_telegram(s, http)
    assert bot.owner_id == 777 and bot.secret == webhook_secret(TOKEN) and bot.can_send_brief
    s = settings.model_copy(update={"telegram_bot_token": SecretStr(TOKEN), "telegram_owner_id": "@fareed"})
    assert _setup_telegram(s, http).owner_id is None  # galat ID = setup mode, sab ke liye band


def test_httpx_info_logs_are_off():
    import app.main  # noqa: F401 - import par hi level set hota hai

    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING


def test_test_page_has_telegram_section(settings, make_graph):
    graph, _ = make_graph("x")
    with TestClient(create_app(settings=settings, graph=graph)) as c:
        html = c.get("/").text
    assert "Telegram jodo" in html and "/v1/telegram/connect" in html


def test_answer_timeout_is_below_telegram_webhook_retry():
    """Telegram ~60s par webhook dobara bhejta hai; hum usse pehle jawab bhejein."""
    from app.telegram.bot import ANSWER_TIMEOUT

    assert ANSWER_TIMEOUT == 50.0
    bot = TelegramBot(TelegramAPI(TOKEN, None), 1, "s")
    assert bot._answer_timeout == ANSWER_TIMEOUT < 60
