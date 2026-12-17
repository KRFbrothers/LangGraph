"""Asli Postgres ke saath tasks + notes tables.

Sirf tab chalta hai jab TEST_DATABASE_URL set ho. Normal `pytest` mein skip hota hai.
"""

import os

import pytest

from app.tasks.store import PostgresTaskStore, ensure_tasks_tables

DB_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DB_URL, reason="TEST_DATABASE_URL set nahi")
SCHEMA = "langgraph_test_tasks"  # asli tables se alag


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
    await ensure_tasks_tables(p, SCHEMA)
    await ensure_tasks_tables(p, SCHEMA)  # dobara chalana safe
    yield PostgresTaskStore(p, SCHEMA)
    async with p.connection() as conn:
        await conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    await p.close()


async def test_tasks_roundtrip(store):
    a = await store.add_task("pehla")
    b = await store.add_task("doosra")
    assert [t.id for t in await store.open_tasks()] == [a.id, b.id]
    done = await store.mark_done(a.id)
    assert done.done and done.done_at is not None
    assert await store.mark_done(a.id) is None  # dobara done = kuch nahi badla
    assert (await store.get_task(a.id)).done
    assert await store.get_task(9999) is None
    assert [t.text for t in await store.open_tasks()] == ["doosra"]


async def test_notes_roundtrip(store):
    await store.add_note("n1")
    await store.add_note("n2")
    assert [n.text for n in await store.recent_notes(10)] == ["n2", "n1"]
    assert len(await store.recent_notes(1)) == 1
