"""Phase 5C: Telegram par /mail aur /event ke Approve/Reject buttons.

Asli graph (memory checkpointer), memory wala ledger, nakli Gmail/Calendar, nakli Telegram.
Yahan pakka karte hain:
- preview ke saath 2 button aate hain, message id ledger mein jaata hai, Google call 0
- owner ka Approve = 1 Google call, buttons hatte hain, preview mein natija
- double-tap = phir bhi 1 call, doosre ko "Pehle hi ho chuka"
- same update_id dobara = duplicate; anjaan user ka click = 0 call, koi jawab nahi
- 16 min baad click = expire, 0 call; naye message ke baad purana click = 0 call
- Reject = 0 call; galat button data = 0 call; write band = pehle jaisa bot
- setWebhook ke allowed_updates mein callback_query; preview HTML escape hota hai
"""

from __future__ import annotations

import json

import httpx
from fastapi.testclient import TestClient

from app.main import create_app
from app.telegram.api import TelegramAPI, webhook_secret
from app.telegram.approvals import BAD_BUTTON, WRITE_HELP, WRITE_OFF_TOAST, parse_callback
from app.telegram.bot import HELP_TEXT, TelegramBot
from tests.write_fakes import EVENT, EVENT_JSON, MAIL, MAIL_JSON, Rig

TOKEN = "123456:ABC-fake-token"
OWNER = 777
STRANGER = 999
THREAD = f"telegram-{OWNER}"


class FakeTelegram:
    """api.telegram.org ki jagah. sendMessage par message_id lautata hai (buttons ke liye)."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.next_id = 500

    def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        body = json.loads(request.content or b"{}")
        self.calls.append((method, body))
        if method == "sendMessage":
            self.next_id += 1
            return httpx.Response(200, json={"ok": True, "result": {"message_id": self.next_id}})
        if method == "getMe":
            return httpx.Response(200, json={"ok": True, "result": {"id": 1, "username": "bot"}})
        return httpx.Response(200, json={"ok": True, "result": True})

    def of(self, method: str) -> list[dict]:
        return [b for m, b in self.calls if m == method]

    def sent_texts(self) -> list[str]:
        return [b["text"] for b in self.of("sendMessage")]


def make_bot(tg: FakeTelegram) -> TelegramBot:
    http = httpx.AsyncClient(transport=httpx.MockTransport(tg.handler))
    return TelegramBot(TelegramAPI(TOKEN, http), OWNER, webhook_secret(TOKEN), typing_every=0.01)


def text_update(text: str, uid: int, sender: int = OWNER) -> dict:
    return {"update_id": uid, "message": {
        "message_id": uid, "from": {"id": sender}, "chat": {"id": sender, "type": "private"},
        "text": text,
    }}


def click(data: str, uid: int, *, message_id: int, sender: int = OWNER,
          text: str = "Preview ka text") -> dict:
    return {"update_id": uid, "callback_query": {
        "id": f"cb{uid}", "from": {"id": sender}, "data": data,
        "message": {"message_id": message_id, "chat": {"id": OWNER, "type": "private"},
                    "text": text},
    }}


async def handle(bot: TelegramBot, rig: Rig, upd: dict, approvals="rig") -> str:
    return await bot.handle_update(
        upd, graph=rig.graph, approvals=rig.service if approvals == "rig" else approvals
    )


async def start_mail(bot, rig, tg, uid=1) -> tuple[str, int]:
    """/mail bhejo. (action_id, preview message id) lautao."""
    assert await handle(bot, rig, text_update(MAIL, uid)) == "awaiting_approval"
    sent = tg.of("sendMessage")[-1]
    buttons = sent["reply_markup"]["inline_keyboard"][0]
    action_id = buttons[0]["callback_data"][2:]
    return action_id, tg.next_id


def toasts(tg: FakeTelegram) -> list[str]:
    return [b.get("text", "") for b in tg.of("answerCallbackQuery")]


# ---------- chhote helpers ----------
def test_parse_callback_only_takes_our_format():
    aid = "a" * 18 + "v9"
    assert parse_callback(f"a:{aid}") == ("approve", aid)
    assert parse_callback(f"r:{aid}") == ("reject", aid)
    assert len(f"a:{aid}".encode()) == 22  # Telegram ki 64 byte seema ke andar
    for bad in (None, 5, "", "x:" + aid, f"a:{aid}0", "a:" + "z" * 20, f"a: {aid}"):
        assert parse_callback(bad) is None


async def test_webhook_registration_asks_for_callback_query():
    tg = FakeTelegram()
    await make_bot(tg).api.set_webhook("https://x.run.app/v1/telegram/webhook", "s")
    assert tg.of("setWebhook")[0]["allowed_updates"] == ["message", "callback_query"]


# ---------- preview + buttons ----------
async def test_mail_preview_comes_with_two_buttons_and_no_google_call():
    rig, tg = Rig(MAIL_JSON), FakeTelegram()
    bot = make_bot(tg)
    action_id, message_id = await start_mail(bot, rig, tg)
    sent = tg.of("sendMessage")[-1]
    assert sent["chat_id"] == OWNER and "To: ravi@example.com" in sent["text"]
    assert sent["reply_markup"] == {"inline_keyboard": [[
        {"text": "Approve", "callback_data": f"a:{action_id}"},
        {"text": "Reject", "callback_data": f"r:{action_id}"},
    ]]}
    row = await rig.store.get(action_id)
    assert row.status == "pending" and row.client == "telegram" and row.thread_id == THREAD
    assert (row.tg_chat_id, row.tg_message_id) == (OWNER, message_id)
    assert rig.google_calls == 0


async def test_preview_is_html_escaped():
    body = json.dumps({"subject": "Test <b>bold</b>", "body": "Hi <script>alert(1)</script> & bye"})
    rig, tg = Rig(body), FakeTelegram()
    bot = make_bot(tg)
    await start_mail(bot, rig, tg)
    text = tg.of("sendMessage")[-1]["text"]
    assert "&lt;script&gt;" in text and "&amp; bye" in text and "&lt;b&gt;bold" in text
    assert "<script>" not in text and "<b>bold" not in text


# ---------- click ----------
async def test_owner_approve_makes_one_draft_and_removes_buttons():
    rig, tg = Rig(MAIL_JSON), FakeTelegram()
    bot = make_bot(tg)
    action_id, message_id = await start_mail(bot, rig, tg)
    out = await handle(bot, rig, click(f"a:{action_id}", 2, message_id=message_id))
    assert out == "callback_approved"
    assert len(rig.gmail.calls) == 1 and rig.google_calls == 1
    assert (await rig.store.get(action_id)).status == "done"
    assert (await rig.store.get(action_id)).decided_via == "telegram"
    assert toasts(tg) == ["Approve ho gaya. Bana raha hoon..."]
    assert tg.of("editMessageReplyMarkup")[0] == {
        "chat_id": OWNER, "message_id": message_id, "reply_markup": {"inline_keyboard": []}}
    edit = tg.of("editMessageText")[-1]
    assert edit["message_id"] == message_id and "Draft ban gaya" in edit["text"]
    assert edit["reply_markup"] == {"inline_keyboard": []}


async def test_event_approve_makes_one_event():
    rig, tg = Rig(EVENT_JSON), FakeTelegram()
    bot = make_bot(tg)
    assert await handle(bot, rig, text_update(EVENT, 1)) == "awaiting_approval"
    data = tg.of("sendMessage")[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    assert await handle(bot, rig, click(data, 2, message_id=tg.next_id)) == "callback_approved"
    assert len(rig.calendar.calls) == 1 and "Event ban gaya" in tg.of("editMessageText")[-1]["text"]


async def test_double_tap_makes_only_one_draft():
    rig, tg = Rig(MAIL_JSON), FakeTelegram()
    bot = make_bot(tg)
    action_id, message_id = await start_mail(bot, rig, tg)
    assert await handle(bot, rig, click(f"a:{action_id}", 2, message_id=message_id)) == "callback_approved"
    assert await handle(bot, rig, click(f"a:{action_id}", 3, message_id=message_id)) == "callback_stale"
    assert rig.google_calls == 1
    assert toasts(tg)[1].startswith("Pehle hi ho chuka")


async def test_same_update_twice_is_duplicate():
    rig, tg = Rig(MAIL_JSON), FakeTelegram()
    bot = make_bot(tg)
    action_id, message_id = await start_mail(bot, rig, tg)
    upd = click(f"a:{action_id}", 2, message_id=message_id)
    assert await handle(bot, rig, upd) == "callback_approved"
    assert await handle(bot, rig, upd) == "duplicate"
    assert rig.google_calls == 1 and len(tg.of("answerCallbackQuery")) == 1


async def test_stranger_click_is_ignored_silently():
    rig, tg = Rig(MAIL_JSON), FakeTelegram()
    bot = make_bot(tg)
    action_id, message_id = await start_mail(bot, rig, tg)
    before = len(tg.calls)
    out = await handle(bot, rig, click(f"a:{action_id}", 2, message_id=message_id, sender=STRANGER))
    assert out == "ignored" and rig.google_calls == 0
    assert len(tg.calls) == before  # na toast, na edit
    assert (await rig.store.get(action_id)).status == "pending"


async def test_click_in_group_chat_is_ignored():
    rig, tg = Rig(MAIL_JSON), FakeTelegram()
    bot = make_bot(tg)
    action_id, message_id = await start_mail(bot, rig, tg)
    upd = click(f"a:{action_id}", 2, message_id=message_id)
    upd["callback_query"]["message"]["chat"]["type"] = "group"
    assert await handle(bot, rig, upd) == "ignored" and rig.google_calls == 0


async def test_reject_makes_nothing():
    rig, tg = Rig(MAIL_JSON), FakeTelegram()
    bot = make_bot(tg)
    action_id, message_id = await start_mail(bot, rig, tg)
    assert await handle(bot, rig, click(f"r:{action_id}", 2, message_id=message_id)) == "callback_rejected"
    assert rig.google_calls == 0 and (await rig.store.get(action_id)).status == "rejected"
    assert "cancel" in tg.of("editMessageText")[-1]["text"]


async def test_click_after_16_minutes_expires_with_zero_calls():
    rig, tg = Rig(MAIL_JSON), FakeTelegram()
    bot = make_bot(tg)
    action_id, message_id = await start_mail(bot, rig, tg)
    rig.clock.advance(16)
    assert await handle(bot, rig, click(f"a:{action_id}", 2, message_id=message_id)) == "callback_expired"
    assert rig.google_calls == 0 and (await rig.store.get(action_id)).status == "expired"
    assert "expire" in toasts(tg)[0]
    assert "expire" in tg.of("editMessageText")[-1]["text"]


async def test_new_message_closes_approval_and_old_click_does_nothing():
    rig, tg = Rig(MAIL_JSON), FakeTelegram()
    bot = make_bot(tg)
    action_id, message_id = await start_mail(bot, rig, tg)
    assert await handle(bot, rig, text_update("hi", 2)) == "answered"
    assert (await rig.store.get(action_id)).status == "superseded"
    assert {"chat_id": OWNER, "message_id": message_id,
            "reply_markup": {"inline_keyboard": []}} in tg.of("editMessageReplyMarkup")
    assert await handle(bot, rig, click(f"a:{action_id}", 3, message_id=message_id)) == "callback_stale"
    assert rig.google_calls == 0
    assert "naye message" in toasts(tg)[-1]


async def test_local_command_also_closes_open_approval():
    rig, tg = Rig(MAIL_JSON), FakeTelegram()
    bot = make_bot(tg)
    action_id, message_id = await start_mail(bot, rig, tg)
    await handle(bot, rig, text_update("/help", 2))
    assert (await rig.store.get(action_id)).status == "superseded"
    assert await handle(bot, rig, click(f"a:{action_id}", 3, message_id=message_id)) == "callback_stale"
    assert rig.google_calls == 0


async def test_bad_button_data_does_nothing():
    rig, tg = Rig(MAIL_JSON), FakeTelegram()
    bot = make_bot(tg)
    action_id, message_id = await start_mail(bot, rig, tg)
    assert await handle(bot, rig, click("a:galat", 2, message_id=message_id)) == "callback_bad"
    assert toasts(tg) == [BAD_BUTTON] and rig.google_calls == 0
    assert (await rig.store.get(action_id)).status == "pending"


async def test_unknown_action_id_is_stale():
    rig, tg = Rig(MAIL_JSON), FakeTelegram()
    bot = make_bot(tg)
    _, message_id = await start_mail(bot, rig, tg)
    assert await handle(bot, rig, click("a:" + "b" * 20, 2, message_id=message_id)) == "callback_stale"
    assert rig.google_calls == 0 and "khula nahi" in toasts(tg)[0]


async def test_click_when_write_is_off():
    rig, tg = Rig(MAIL_JSON), FakeTelegram()
    bot = make_bot(tg)
    out = await handle(bot, rig, click("a:" + "c" * 20, 1, message_id=9), approvals=None)
    assert out == "callback_off" and toasts(tg) == [WRITE_OFF_TOAST] and rig.google_calls == 0


# ---------- write band = pehle jaisa bot ----------
async def test_write_off_mail_gets_plain_text_and_help_has_no_mail():
    rig, tg = Rig(write_on=False), FakeTelegram()
    bot = make_bot(tg)
    assert await handle(bot, rig, text_update(MAIL, 1), approvals=None) == "answered"
    sent = tg.of("sendMessage")[-1]
    assert "Write band hai" in sent["text"] and "reply_markup" not in sent
    await handle(bot, rig, text_update("/help", 2), approvals=None)
    assert "/mail" not in tg.sent_texts()[-1]


async def test_help_shows_mail_and_event_when_write_on():
    rig, tg = Rig(MAIL_JSON), FakeTelegram()
    bot = make_bot(tg)
    await handle(bot, rig, text_update("/help", 1))
    assert "/mail" in tg.sent_texts()[-1] and "/event" in tg.sent_texts()[-1]
    assert "/mail" not in HELP_TEXT and "/mail" in WRITE_HELP


# ---------- webhook route ----------
def test_webhook_route_passes_approvals_to_bot(settings):
    rig, tg = Rig(MAIL_JSON), FakeTelegram()
    bot = make_bot(tg)
    app = create_app(settings=settings, graph=rig.graph, telegram=bot, approvals=rig.service)
    headers = {"X-Telegram-Bot-Api-Secret-Token": bot.secret}
    with TestClient(app) as c:
        r = c.post("/v1/telegram/webhook", json=text_update(MAIL, 1), headers=headers)
        assert r.json()["result"] == "awaiting_approval"
        data = tg.of("sendMessage")[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        r = c.post("/v1/telegram/webhook", json=click(data, 2, message_id=tg.next_id),
                   headers=headers)
        assert r.json()["result"] == "callback_approved"
        # Galat secret wala nakli click kuch nahi karta.
        r = c.post("/v1/telegram/webhook", json=click(data, 3, message_id=tg.next_id),
                   headers={"X-Telegram-Bot-Api-Secret-Token": "galat"})
        assert r.status_code == 401
    assert rig.google_calls == 1
