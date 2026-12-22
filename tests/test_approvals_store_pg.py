"""Asli Postgres ke saath write_actions ledger.

Sabse zaroori test: 2 Approve ek saath = sirf 1 jeete (atomic UPDATE ... WHERE status = 'pending').
Sirf tab chalta hai jab TEST_DATABASE_URL set ho. Normal `pytest` mein skip hota hai.
"""

import asyncio
import os

import pytest

from app.approvals.store import ActionOpen, PostgresApprovalStore, ensure_write_actions_table

DB_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DB_URL, reason="TEST_DATABASE_URL set nahi")
THREAD = "pytest-write-actions"  # asli chats se takraaye nahi
P = {"to": "ravi@example.com", "subject": "S", "body": "B", "n": 3}


@pytest.fixture
async def pool():
    from app.config import Settings
    from app.db.pool import ensure_schema, make_pool

    s = Settings(
        database_url=DB_URL, gemini_api_key="x", owner_email="o@e.com",
        owner_api_key="k", jwt_secret="j" * 32, _env_file=None,
    )
    p = make_pool(s)
    await p.open()
    await ensure_schema(p, s.db_schema)
    await ensure_write_actions_table(p, s.db_schema)
    await ensure_write_actions_table(p, s.db_schema)  # dobara chalana safe

    async def clean():
        async with p.connection() as conn:
            await conn.execute(
                "DELETE FROM langgraph.write_actions WHERE thread_id LIKE %s", (THREAD + "%",)
            )

    await clean()
    yield p
    await clean()
    await p.close()


async def make(store, aid, thread=THREAD, ttl=15):
    return await store.create(action_id=aid, thread_id=thread, client="web",
                              kind="gmail_draft", payload=P, ttl_minutes=ttl)


async def test_create_get_and_payload_roundtrip(pool):
    store = PostgresApprovalStore(pool)
    row = await make(store, "a" * 20)
    got = await store.get("a" * 20)
    assert got.status == "pending" and got.payload == P and got.payload_hash == row.payload_hash
    assert (got.expires_at - got.created_at).total_seconds() == pytest.approx(900, abs=2)


async def test_two_claims_at_once_only_one_wins(pool):
    store = PostgresApprovalStore(pool)
    await make(store, "b" * 20)
    results = await asyncio.gather(*[
        store.claim("b" * 20, THREAD, "approved", "web") for _ in range(5)
    ])
    assert sum(r is not None for r in results) == 1
    starts = await asyncio.gather(*[store.start_execute("b" * 20) for _ in range(5)])
    assert sum(r is not None for r in starts) == 1


async def test_expired_cannot_be_claimed(pool):
    store = PostgresApprovalStore(pool)
    await make(store, "c" * 20, ttl=0)
    assert await store.claim("c" * 20, THREAD, "approved", "web") is None
    assert (await store.expire("c" * 20, THREAD)).status == "expired"


async def test_one_open_per_thread_and_close_pending(pool):
    store = PostgresApprovalStore(pool)
    await make(store, "d" * 20)
    with pytest.raises(ActionOpen):
        await make(store, "e" * 20)
    closed = await store.close_pending(THREAD)
    assert [r.status for r in closed] == ["superseded"]
    await make(store, "e" * 20)
    await make(store, "f" * 20, thread=THREAD + "-2")


async def test_finish_and_bad_id_rejected_by_db(pool):
    store = PostgresApprovalStore(pool)
    await make(store, "g" * 20)
    await store.claim("g" * 20, THREAD, "approved", "web")
    await store.start_execute("g" * 20)
    assert (await store.finish("g" * 20, ok=True, result="draft9")).result == "draft9"
    with pytest.raises(Exception):  # CHECK constraint: sirf a-v + 0-9
        await make(store, "Z" * 20, thread=THREAD + "-3")


async def test_set_telegram_saves_message_id_and_close_returns_it(pool):
    # Phase 5C: preview ka message id ledger mein, taaki naye message par buttons hata sakein.
    store = PostgresApprovalStore(pool)
    await make(store, "t" * 20)
    row = await store.set_telegram("t" * 20, 777, 501)
    assert (row.tg_chat_id, row.tg_message_id, row.status) == (777, 501, "pending")
    assert await store.set_telegram("u" * 20, 777, 502) is None  # row hi nahi
    closed = await store.close_pending(THREAD)
    assert [(r.tg_chat_id, r.tg_message_id, r.status) for r in closed] == [(777, 501, "superseded")]
