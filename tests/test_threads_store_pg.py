"""Phase 6A: asli Postgres ke saath threads table.

Sirf tab chalta hai jab TEST_DATABASE_URL set ho. Normal `pytest` mein skip hota hai.
"""

import asyncio
import os

import pytest

from app.threads.store import PostgresThreadStore, create_table_sql, ensure_threads_table

DB_URL = os.environ.get("TEST_DATABASE_URL")
SCHEMA = "langgraph_test_threads"  # asli tables se alag


def test_create_table_sql_shape():
    # SQL ka shape DB ke bina bhi check (columns aur defaults spec jaise).
    stmts = [repr(s) for s in create_table_sql("langgraph")]
    table = stmts[0]
    for part in (
        "thread_id TEXT PRIMARY KEY",
        "title TEXT NOT NULL",
        "client TEXT NOT NULL DEFAULT 'web'",
        "created_at TIMESTAMPTZ NOT NULL DEFAULT now()",
        "updated_at TIMESTAMPTZ NOT NULL DEFAULT now()",
    ):
        assert part in table
    assert "updated_at DESC" in stmts[1]


needs_db = pytest.mark.skipif(not DB_URL, reason="TEST_DATABASE_URL set nahi")


@pytest.fixture
async def store():
    from app.config import Settings
    from app.db.pool import ensure_schema, make_pool

    s = Settings(
        database_url=DB_URL, gemini_api_key="x", owner_email="o@e.com",
        owner_api_key="k", jwt_secret="j" * 32, _env_file=None,
    )
    p = make_pool(s)
    await p.open()
    async with p.connection() as conn:
        await conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    await ensure_schema(p, SCHEMA)
    await ensure_threads_table(p, SCHEMA)
    await ensure_threads_table(p, SCHEMA)  # dobara chalana safe
    yield PostgresThreadStore(p, SCHEMA)
    async with p.connection() as conn:
        await conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    await p.close()


@needs_db
async def test_touch_keeps_first_title_and_bumps_updated_at(store):
    await store.touch("t1", title="pehla title", client="android")
    [row] = await store.list_recent()
    assert (row.title, row.client) == ("pehla title", "android")
    created, updated = row.created_at, row.updated_at

    await asyncio.sleep(0.01)
    await store.touch("t1", title="naya title", client="web")
    [row] = await store.list_recent()
    assert (row.title, row.client) == ("pehla title", "android")  # overwrite nahi
    assert row.created_at == created
    assert row.updated_at > updated


@needs_db
async def test_list_order_and_limit(store):
    for tid in ("a", "b", "c"):
        await store.touch(tid, title=tid, client="web")
        await asyncio.sleep(0.01)
    await store.touch("a", title="ignored", client="web")  # a ab sabse naya
    assert [r.thread_id for r in await store.list_recent()] == ["a", "c", "b"]
    assert [r.thread_id for r in await store.list_recent(2)] == ["a", "c"]
    assert (await store.list_recent())[0].title == "a"
