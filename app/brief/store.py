"""Bane hue briefs ki table: langgraph.morning_briefs (din ke hisaab se ek).

    day        | text | mail_count | event_count | email_mode | used_llm | created_at
    -----------+------+------------+-------------+------------+----------+-----------
    2026-12-18 | ...  | 6          | 3           | subject    | true     | 01:30 UTC

Same din dobara request aaye (Scheduler ka retry, ya button) to yahin se purana
brief lautta hai, Gemini ko dobara call nahi. Table app startup par khud banti
hai (daily_usage jaisi). Mail ka pura text kabhi save nahi hota, sirf brief.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Protocol

from psycopg import sql
from psycopg.rows import dict_row


@dataclass
class BriefRecord:
    day: date
    text: str
    mail_count: int
    event_count: int
    email_mode: str
    used_llm: bool  # False = Gemini ke bina seedhi list (limit ya error)
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class BriefStore(Protocol):
    async def get(self, day: date) -> BriefRecord | None: ...
    async def save(self, rec: BriefRecord) -> None: ...


class InMemoryBriefStore:
    """Tests aur bina-DB mode ke liye."""

    def __init__(self):
        self.items: dict[date, BriefRecord] = {}

    async def get(self, day: date) -> BriefRecord | None:
        return self.items.get(day)

    async def save(self, rec: BriefRecord) -> None:
        self.items[rec.day] = rec


def create_table_sql(schema: str) -> sql.Composed:
    return sql.SQL(
        "CREATE TABLE IF NOT EXISTS {} ("
        "day DATE PRIMARY KEY, "
        "text TEXT NOT NULL, "
        "mail_count INT NOT NULL DEFAULT 0, "
        "event_count INT NOT NULL DEFAULT 0, "
        "email_mode TEXT NOT NULL, "
        "used_llm BOOLEAN NOT NULL, "
        "created_at TIMESTAMPTZ NOT NULL DEFAULT now())"
    ).format(sql.Identifier(schema, "morning_briefs"))


async def ensure_briefs_table(pool, schema: str = "langgraph") -> None:
    """Table na ho to bana do. Dobara chalane par kuch nahi hota."""
    async with pool.connection() as conn:
        await conn.execute(create_table_sql(schema))


class PostgresBriefStore:
    def __init__(self, pool, schema: str = "langgraph"):
        self._pool = pool
        table = sql.Identifier(schema, "morning_briefs")
        self._get = sql.SQL(
            "SELECT day, text, mail_count, event_count, email_mode, used_llm, created_at "
            "FROM {} WHERE day = %s"
        ).format(table)
        self._save = sql.SQL(
            "INSERT INTO {} (day, text, mail_count, event_count, email_mode, used_llm, created_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (day) DO UPDATE SET text = EXCLUDED.text, "
            "mail_count = EXCLUDED.mail_count, event_count = EXCLUDED.event_count, "
            "email_mode = EXCLUDED.email_mode, used_llm = EXCLUDED.used_llm, "
            "created_at = EXCLUDED.created_at"
        ).format(table)

    async def get(self, day: date) -> BriefRecord | None:
        async with self._pool.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            await cur.execute(self._get, (day,))
            row = await cur.fetchone()
        return BriefRecord(**row) if row else None

    async def save(self, rec: BriefRecord) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(self._save, (
                rec.day, rec.text, rec.mail_count, rec.event_count,
                rec.email_mode, rec.used_llm, rec.created_at,
            ))
