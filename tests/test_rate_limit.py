"""Rozana counters: memory wala aur Postgres wala (nakli pool ke saath, bina DB)."""

from contextlib import asynccontextmanager
from datetime import date

import pytest

from app.db.daily_usage import PostgresDailyCounter, ensure_daily_usage_table
from app.llm.rate_limit import DailyLimitReached, InMemoryDailyCounter


async def test_in_memory_counter_is_async_and_stops_at_limit():
    c = InMemoryDailyCounter(limit=2)
    await c.take()
    await c.take()
    assert c.used == 2 and c.near_limit
    with pytest.raises(DailyLimitReached):
        await c.take()


# ---------- Nakli Postgres pool ----------
class FakeCursor:
    def __init__(self, row):
        self._row = row

    async def fetchone(self):
        return self._row


class FakeConn:
    """daily_usage upsert ki nakal: row nahi to used=1, warna used < limit par +1."""

    def __init__(self, db):
        self.db = db

    async def execute(self, query, params=None):
        self.db.queries.append((query, params))
        if params is None:  # CREATE TABLE
            return FakeCursor(None)
        day, kind, limit = params
        key = (day, kind)
        if key not in self.db.rows:
            self.db.rows[key] = 1
            return FakeCursor({"used": 1})
        if self.db.rows[key] < limit:
            self.db.rows[key] += 1
            return FakeCursor({"used": self.db.rows[key]})
        return FakeCursor(None)  # WHERE ne rok diya = 0 rows


class FakePool:
    def __init__(self, fail=False):
        self.rows: dict = {}
        self.queries: list = []
        self.fail = fail

    @asynccontextmanager
    async def connection(self):
        if self.fail:
            raise OSError("db down")
        yield FakeConn(self)


def sql_text(query) -> str:
    return query.as_string(None) if hasattr(query, "as_string") else str(query)


async def test_ensure_table_sql():
    pool = FakePool()
    await ensure_daily_usage_table(pool, "langgraph")
    text = sql_text(pool.queries[0][0])
    assert 'CREATE TABLE IF NOT EXISTS "langgraph".daily_usage' in text
    assert "PRIMARY KEY (day, kind)" in text


async def test_postgres_counter_uses_atomic_upsert_and_raises_at_limit():
    pool = FakePool()
    day = date(2026, 12, 12)
    c = PostgresDailyCounter(pool, "llm", 2, today=lambda: day)
    await c.take()
    await c.take()
    with pytest.raises(DailyLimitReached, match="llm"):
        await c.take()
    assert pool.rows == {(day, "llm"): 2}
    query, params = pool.queries[0]
    text = sql_text(query)
    assert "ON CONFLICT (day, kind) DO UPDATE SET used = daily_usage.used + 1" in text
    assert "WHERE daily_usage.used < %s" in text and "RETURNING used" in text
    assert params == (day, "llm", 2)


async def test_postgres_counter_keeps_kinds_and_days_apart():
    pool = FakePool()
    days = iter([date(2026, 12, 12), date(2026, 12, 12), date(2026, 12, 13)])
    llm = PostgresDailyCounter(pool, "llm", 1, today=lambda: next(days))
    web = PostgresDailyCounter(pool, "web", 1, today=lambda: date(2026, 12, 12))
    await llm.take()
    await web.take()  # alag kind, alag ginti
    with pytest.raises(DailyLimitReached):
        await llm.take()
    await llm.take()  # naya din, ginti phir 1 se


async def test_restart_does_not_reset_count():
    # Naya counter object (jaise Cloud Run restart) wahi DB ginti dekhta hai.
    pool = FakePool()
    day = date(2026, 12, 12)
    await PostgresDailyCounter(pool, "web", 1, today=lambda: day).take()
    with pytest.raises(DailyLimitReached):
        await PostgresDailyCounter(pool, "web", 1, today=lambda: day).take()


async def test_zero_limit_blocks_without_db_call():
    pool = FakePool()
    with pytest.raises(DailyLimitReached):
        await PostgresDailyCounter(pool, "embed", 0).take()
    assert pool.queries == []


async def test_db_failure_falls_back_to_memory_counter():
    c = PostgresDailyCounter(FakePool(fail=True), "llm", 1)
    await c.take()  # DB down par bhi chat chalta hai
    with pytest.raises(DailyLimitReached):
        await c.take()  # memory wala counter limit pakadta hai


def test_unknown_kind_rejected():
    with pytest.raises(ValueError):
        PostgresDailyCounter(FakePool(), "galat", 5)
