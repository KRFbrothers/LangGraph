"""Asli Postgres ke saath morning_briefs table.

Sirf tab chalta hai jab TEST_DATABASE_URL set ho. Normal `pytest` mein skip hota hai.
"""

import os
from datetime import date

import pytest

from app.brief.store import BriefRecord, PostgresBriefStore, ensure_briefs_table

DB_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DB_URL, reason="TEST_DATABASE_URL set nahi")
TEST_DAY = date(2000, 1, 1)  # asli dino se takraaye nahi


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
    await ensure_briefs_table(p, s.db_schema)
    await ensure_briefs_table(p, s.db_schema)  # dobara chalana safe
    async with p.connection() as conn:
        await conn.execute("DELETE FROM langgraph.morning_briefs WHERE day = %s", (TEST_DAY,))
    yield p
    async with p.connection() as conn:
        await conn.execute("DELETE FROM langgraph.morning_briefs WHERE day = %s", (TEST_DAY,))
    await p.close()


async def test_save_get_and_upsert(pool):
    store = PostgresBriefStore(pool)
    assert await store.get(TEST_DAY) is None
    await store.save(BriefRecord(TEST_DAY, "list", 1, 2, "subject", False))
    await store.save(BriefRecord(TEST_DAY, "brief", 3, 4, "subject", True))
    got = await store.get(TEST_DAY)
    assert got.text == "brief" and got.used_llm and got.mail_count == 3 and got.event_count == 4
