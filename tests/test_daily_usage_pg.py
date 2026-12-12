"""Asli Postgres ke saath daily_usage counter.

Sirf tab chalta hai jab TEST_DATABASE_URL set ho. Normal `pytest` mein skip hota hai.
"""

import asyncio
import os
from datetime import date

import pytest

from app.llm.rate_limit import DailyLimitReached

DB_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DB_URL, reason="TEST_DATABASE_URL set nahi")
TEST_DAY = date(2000, 1, 1)  # asli dino ki ginti se takraaye nahi


@pytest.fixture
async def pool():
    from app.config import Settings
    from app.db.daily_usage import ensure_daily_usage_table
    from app.db.pool import ensure_schema, make_pool

    s = Settings(
        database_url=DB_URL, gemini_api_key="x", owner_email="o@e.com",
        owner_api_key="k", jwt_secret="j" * 32, _env_file=None,
    )
    p = make_pool(s)
    await p.open()
    await ensure_schema(p, s.db_schema)
    await ensure_daily_usage_table(p, s.db_schema)
    await ensure_daily_usage_table(p, s.db_schema)  # dobara chalane par bhi kuch na toote
    yield p
    async with p.connection() as conn:
        await conn.execute("DELETE FROM langgraph.daily_usage WHERE day = %s", (TEST_DAY,))
    await p.close()


async def test_concurrent_takes_never_pass_limit(pool):
    from app.db.daily_usage import PostgresDailyCounter

    c = PostgresDailyCounter(pool, "web", 3, today=lambda: TEST_DAY)
    results = await asyncio.gather(*(c.take() for _ in range(8)), return_exceptions=True)
    assert sum(r is None for r in results) == 3
    assert sum(isinstance(r, DailyLimitReached) for r in results) == 5
