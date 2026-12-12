"""Rozana ki ginti (LLM / embedding / web search) Postgres mein.

Pehle counter sirf memory mein tha, to Cloud Run restart par 0 ho jaata tha
aur apni rakhi hui limit bekaar ho jaati thi. Ab ginti `daily_usage` table
mein hai:

    day   | kind  | used
    ------+-------+-----
    12-12 | llm   | 37
    12-12 | web   | 4

Ek hi SQL (INSERT ... ON CONFLICT ... WHERE used < limit) ginti badhata hai
aur limit bhi check karta hai. Ye atomic hai: do requests ek saath aayein to
bhi limit paar nahi hoti. 0 rows wapas aayein = limit poori.

DB fail ho jaaye (network, pooler) to chat band nahi hota: us waqt memory
wala counter ginti sambhal leta hai, aur logs mein warning aati hai.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date

from psycopg import sql
from psycopg_pool import AsyncConnectionPool

from app.llm.rate_limit import DailyLimitReached, InMemoryDailyCounter

log = logging.getLogger(__name__)

KINDS = ("llm", "embed", "web")


def create_table_sql(schema: str) -> sql.Composed:
    return sql.SQL(
        "CREATE TABLE IF NOT EXISTS {}.daily_usage ("
        "day DATE NOT NULL, "
        "kind TEXT NOT NULL, "
        "used INT NOT NULL DEFAULT 0, "
        "PRIMARY KEY (day, kind))"
    ).format(sql.Identifier(schema))


def take_sql(schema: str) -> sql.Composed:
    # used = 1 se shuru (pehli call), phir har call par +1, par sirf limit se neeche.
    return sql.SQL(
        "INSERT INTO {table} AS daily_usage (day, kind, used) VALUES (%s, %s, 1) "
        "ON CONFLICT (day, kind) DO UPDATE SET used = daily_usage.used + 1 "
        "WHERE daily_usage.used < %s "
        "RETURNING used"
    ).format(table=sql.Identifier(schema, "daily_usage"))


async def ensure_daily_usage_table(pool: AsyncConnectionPool, schema: str = "langgraph") -> None:
    """Table na ho to bana do. Dobara chalane par kuch nahi hota."""
    async with pool.connection() as conn:
        await conn.execute(create_table_sql(schema))


class PostgresDailyCounter:
    """Ek `kind` ("llm", "embed", "web") ki rozana ginti, DB mein."""

    def __init__(
        self,
        pool: AsyncConnectionPool,
        kind: str,
        limit: int,
        *,
        schema: str = "langgraph",
        today: Callable[[], date] = date.today,
    ) -> None:
        if kind not in KINDS:
            raise ValueError(f"kind {kind!r} galat hai, inmein se ek chahiye: {KINDS}")
        self._pool = pool
        self.kind = kind
        self.limit = limit
        self._sql = take_sql(schema)
        self._today = today
        # DB down ho to isse ginti (restart par 0, par chat band nahi hota).
        self._fallback = InMemoryDailyCounter(limit=limit)

    def _limit_error(self) -> DailyLimitReached:
        return DailyLimitReached(
            f"Aaj ki {self.limit} '{self.kind}' calls poori ho gayi. Kal try karo."
        )

    async def take(self) -> None:
        """Ek call ginna. Limit paar ho to DailyLimitReached."""
        if self.limit <= 0:
            # limit 0 = feature band. INSERT pehli row 1 se banata, isliye pehle hi roko.
            raise self._limit_error()
        try:
            async with self._pool.connection() as conn:
                cur = await conn.execute(self._sql, (self._today(), self.kind, self.limit))
                row = await cur.fetchone()
        except Exception:  # noqa: BLE001 - ginti ki wajah se chat band nahi karna
            log.warning("daily_usage DB fail (%s), memory counter use ho raha hai", self.kind)
            self._fallback.take_sync()
            return
        if row is None:
            raise self._limit_error()
