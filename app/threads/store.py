"""Phase 6A: chhoti thread list (Web aur Android UI ke sidebar ke liye).

    langgraph.threads
    thread_id  | title                       | client  | created_at | updated_at
    -----------+-----------------------------+---------+------------+-----------
    9f2c...    | Kal ki meeting ka agenda...  | android | 12-22 ...  | 12-22 ...

Simple shabdon mein:
- LangGraph ki apni `checkpoints` table badi aur andar ki cheez hai. Usse scan
  karke list banana dheema aur naazuk hai. Isliye ye alag chhoti table.
- Har message par (POST /v1/threads/{id}/runs/stream) `touch()` chalta hai:
  naya thread = row banti hai (title pehle message se), purana thread = sirf
  updated_at badalta hai. Title kabhi overwrite nahi hota.
- GET /v1/threads isi table se `updated_at DESC` (naya pehle) list deta hai.

Table app startup par khud banti hai (tasks / daily_usage jaisi). Na bane to
memory wali list chalti hai (restart par gayab); chat phir bhi band nahi hota.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol

from psycopg import sql
from psycopg.rows import dict_row

TITLE_MAX_CHARS = 60


def _now() -> datetime:
    return datetime.now(timezone.utc)


def make_title(message: str, max_chars: int = TITLE_MAX_CHARS) -> str:
    """Pehle message se chhota saaf title. Lamba ho to kaat ke "…" (kul max_chars)."""
    text = re.sub(r"\s+", " ", message or "").strip()
    if not text:
        return "Naya chat"
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1].rstrip() + "…"


@dataclass
class ThreadRow:
    thread_id: str
    title: str
    client: str
    created_at: datetime
    updated_at: datetime


class ThreadStore(Protocol):
    async def touch(self, thread_id: str, *, title: str, client: str) -> None: ...
    async def list_recent(self, limit: int = 30) -> list[ThreadRow]: ...


class InMemoryThreadStore:
    """Tests aur DB fallback ke liye. Restart par sab gayab."""

    def __init__(self, clock: Callable[[], datetime] = _now):
        self._clock = clock
        self.rows: dict[str, ThreadRow] = {}

    async def touch(self, thread_id: str, *, title: str, client: str) -> None:
        now = self._clock()
        row = self.rows.get(thread_id)
        if row is None:
            self.rows[thread_id] = ThreadRow(thread_id, title, client, now, now)
        else:
            row.updated_at = now  # title aur client purane hi rehte hain

    async def list_recent(self, limit: int = 30) -> list[ThreadRow]:
        rows = sorted(self.rows.values(), key=lambda r: r.updated_at, reverse=True)
        return rows[:limit]


def create_table_sql(schema: str) -> list[sql.Composed]:
    # Pool mein prepare_threshold=0 hai, isliye ek SQL mein ek hi statement.
    table = sql.Identifier(schema, "threads")
    return [
        sql.SQL(
            "CREATE TABLE IF NOT EXISTS {} ("
            "thread_id TEXT PRIMARY KEY, "
            "title TEXT NOT NULL, "
            "client TEXT NOT NULL DEFAULT 'web', "
            "created_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
            "updated_at TIMESTAMPTZ NOT NULL DEFAULT now())"
        ).format(table),
        # List hamesha "naya pehle" maangti hai.
        sql.SQL("CREATE INDEX IF NOT EXISTS threads_updated_at_idx ON {} (updated_at DESC)").format(
            table
        ),
    ]


async def ensure_threads_table(pool, schema: str = "langgraph") -> None:
    """Table na ho to bana do. Dobara chalane par kuch nahi hota."""
    async with pool.connection() as conn:
        for stmt in create_table_sql(schema):
            await conn.execute(stmt)


class PostgresThreadStore:
    def __init__(self, pool, schema: str = "langgraph"):
        self._pool = pool
        table = sql.Identifier(schema, "threads")
        # Ek atomic SQL: naya thread = INSERT, purana = sirf updated_at.
        # ON CONFLICT mein title/client nahi chhute, isliye pehla title bana rehta hai.
        self._touch = sql.SQL(
            "INSERT INTO {} (thread_id, title, client) VALUES (%s, %s, %s) "
            "ON CONFLICT (thread_id) DO UPDATE SET updated_at = now()"
        ).format(table)
        self._list = sql.SQL(
            "SELECT thread_id, title, client, created_at, updated_at FROM {} "
            "ORDER BY updated_at DESC, thread_id LIMIT %s"
        ).format(table)

    async def touch(self, thread_id: str, *, title: str, client: str) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(self._touch, (thread_id, title, client))

    async def list_recent(self, limit: int = 30) -> list[ThreadRow]:
        async with self._pool.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            await cur.execute(self._list, (limit,))
            return [ThreadRow(**r) for r in await cur.fetchall()]
