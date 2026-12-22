"""Phase 5B: write_actions ledger ke rules (memory wala store; Postgres wala test_approvals_store_pg.py mein).

Status sirf aage badhta hai, aur har badlaav sirf ek baar jeet-ta hai.
"""

import re

import pytest

from app.approvals.store import (
    STALE_MINUTES,
    ActionOpen,
    InMemoryApprovalStore,
    new_action_id,
    payload_hash,
)
from tests.write_fakes import Clock

P = {"to": "ravi@example.com", "subject": "S", "body": "B"}


def make():
    clock = Clock()
    return InMemoryApprovalStore(clock=clock), clock


async def create(store, aid="a" * 20, thread="t1", ttl=15):
    return await store.create(action_id=aid, thread_id=thread, client="web",
                              kind="gmail_draft", payload=P, ttl_minutes=ttl)


def test_action_id_fits_calendar_event_id_rule():
    ids = {new_action_id() for _ in range(200)}
    assert len(ids) == 200
    assert all(re.fullmatch(r"[a-v0-9]{20}", i) for i in ids)


def test_payload_hash_ignores_key_order():
    assert payload_hash({"a": 1, "b": "x"}) == payload_hash({"b": "x", "a": 1})
    assert payload_hash({"a": 1}) != payload_hash({"a": 2})


async def test_create_sets_15_min_expiry_and_hash():
    store, clock = make()
    row = await create(store)
    assert row.status == "pending" and row.payload_hash == payload_hash(P)
    assert (row.expires_at - clock.now).total_seconds() == 15 * 60


async def test_claim_wins_only_once():
    store, _ = make()
    await create(store)
    assert (await store.claim("a" * 20, "t1", "approved", "web")).status == "approved"
    assert await store.claim("a" * 20, "t1", "approved", "web") is None
    assert await store.claim("a" * 20, "t1", "rejected", "web") is None


async def test_claim_needs_same_thread():
    store, _ = make()
    await create(store)
    assert await store.claim("a" * 20, "t2", "approved", "web") is None
    assert (await store.get("a" * 20)).status == "pending"


async def test_expiry_is_lazy():
    store, clock = make()
    await create(store)
    assert await store.expire("a" * 20, "t1") is None  # abhi time baaki
    clock.advance(15)
    assert await store.claim("a" * 20, "t1", "approved", "web") is None
    assert (await store.expire("a" * 20, "t1")).status == "expired"
    assert await store.expire("a" * 20, "t1") is None


async def test_execute_only_from_approved_and_once():
    store, _ = make()
    await create(store)
    assert await store.start_execute("a" * 20) is None  # pending se nahi
    await store.claim("a" * 20, "t1", "approved", "web")
    assert (await store.start_execute("a" * 20)).status == "executing"
    assert await store.start_execute("a" * 20) is None
    assert (await store.finish("a" * 20, ok=True, result="d1")).status == "done"
    assert await store.finish("a" * 20, ok=False, error="x") is None  # done ke baad kuch nahi


async def test_one_open_action_per_thread_and_close_pending():
    store, _ = make()
    await create(store)
    with pytest.raises(ActionOpen):
        await create(store, aid="b" * 20)
    await create(store, aid="c" * 20, thread="t2")  # doosri chat theek
    closed = await store.close_pending("t1")
    assert [r.status for r in closed] == ["superseded"]
    assert await store.claim("a" * 20, "t1", "approved", "web") is None
    await create(store, aid="b" * 20)  # ab naya ban sakta hai


async def test_stuck_executing_row_is_failed_after_10_minutes():
    store, clock = make()
    await create(store)
    await store.claim("a" * 20, "t1", "approved", "web")
    await store.start_execute("a" * 20)
    with pytest.raises(ActionOpen):
        await create(store, aid="b" * 20)
    clock.advance(STALE_MINUTES + 1)
    await create(store, aid="b" * 20)
    assert (await store.get("a" * 20)).status == "failed"


async def test_bad_kind_or_status_refused():
    store, _ = make()
    with pytest.raises(ValueError):
        await store.create(action_id="a" * 20, thread_id="t", client="web", kind="gmail_send",
                           payload=P, ttl_minutes=15)
    await create(store)
    with pytest.raises(ValueError):
        await store.claim("a" * 20, "t1", "done", "web")


async def test_set_telegram_keeps_status_and_close_returns_message_id():
    store = InMemoryApprovalStore()
    await store.create(action_id="t" * 20, thread_id="telegram-7", client="telegram",
                       kind="gmail_draft", payload={"a": 1}, ttl_minutes=15)
    row = await store.set_telegram("t" * 20, 7, 501)
    assert (row.tg_chat_id, row.tg_message_id, row.status) == (7, 501, "pending")
    assert await store.set_telegram("u" * 20, 7, 502) is None
    closed = await store.close_pending("telegram-7")
    assert [(r.tg_chat_id, r.tg_message_id) for r in closed] == [(7, 501)]
