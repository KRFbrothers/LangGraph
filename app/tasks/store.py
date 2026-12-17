"""Tasks aur notes ki tables (Phase 3, PR C).

    langgraph.tasks                         langgraph.notes
    id | text          | done | ...         id | text            | created_at
    ---+---------------+------+----         ---+-----------------+-----------
    3  | Ravi ko invoice | false            1  | Wifi ka naya plan ...

Chat mein "/task ..." se task judta hai, "/done 3" se poora hota hai
(dekho app/tasks/commands.py). Tables app startup par khud banti hain
(daily_usage jaisi). Sirf owner ke apne likhe tasks/notes; koi mail ka text nahi.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Protocol

from psycopg import sql
from psycopg.rows import dict_row


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class TaskItem:
    id: int
    text: str
    done: bool = False
    created_at: datetime = field(default_factory=_now)
    done_at: datetime | None = None


@dataclass
class NoteItem:
    id: int
    text: str
    created_at: datetime = field(default_factory=_now)


class TaskStore(Protocol):
    async def add_task(self, text: str) -> TaskItem: ...
    async def open_tasks(self, limit: int = 50) -> list[TaskItem]: ...
    async def get_task(self, task_id: int) -> TaskItem | None: ...
    async def mark_done(self, task_id: int) -> TaskItem | None: ...
    async def add_note(self, text: str) -> NoteItem: ...
    async def recent_notes(self, limit: int = 10) -> list[NoteItem]: ...


class InMemoryTaskStore:
    """Tests ke liye. Restart par sab gayab."""

    def __init__(self):
        self.tasks: dict[int, TaskItem] = {}
        self.notes: dict[int, NoteItem] = {}

    async def add_task(self, text: str) -> TaskItem:
        item = TaskItem(id=len(self.tasks) + 1, text=text)
        self.tasks[item.id] = item
        return item

    async def open_tasks(self, limit: int = 50) -> list[TaskItem]:
        return [t for t in self.tasks.values() if not t.done][:limit]

    async def get_task(self, task_id: int) -> TaskItem | None:
        return self.tasks.get(task_id)

    async def mark_done(self, task_id: int) -> TaskItem | None:
        item = self.tasks.get(task_id)
        if item and not item.done:
            item.done, item.done_at = True, _now()
            return item
        return None

    async def add_note(self, text: str) -> NoteItem:
        item = NoteItem(id=len(self.notes) + 1, text=text)
        self.notes[item.id] = item
        return item

    async def recent_notes(self, limit: int = 10) -> list[NoteItem]:
        return list(reversed(self.notes.values()))[:limit]


def create_tables_sql(schema: str) -> list[sql.Composed]:
    # Pool mein prepare_threshold=0 hai, isliye ek SQL mein ek hi statement.
    return [
        sql.SQL(
            "CREATE TABLE IF NOT EXISTS {} ("
            "id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY, "
            "text TEXT NOT NULL, "
            "done BOOLEAN NOT NULL DEFAULT false, "
            "created_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
            "done_at TIMESTAMPTZ)"
        ).format(sql.Identifier(schema, "tasks")),
        sql.SQL(
            "CREATE TABLE IF NOT EXISTS {} ("
            "id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY, "
            "text TEXT NOT NULL, "
            "created_at TIMESTAMPTZ NOT NULL DEFAULT now())"
        ).format(sql.Identifier(schema, "notes")),
    ]


async def ensure_tasks_tables(pool, schema: str = "langgraph") -> None:
    """Tables na hon to bana do. Dobara chalane par kuch nahi hota."""
    async with pool.connection() as conn:
        for stmt in create_tables_sql(schema):
            await conn.execute(stmt)


class PostgresTaskStore:
    def __init__(self, pool, schema: str = "langgraph"):
        self._pool = pool
        tasks = sql.Identifier(schema, "tasks")
        notes = sql.Identifier(schema, "notes")
        cols = sql.SQL("id, text, done, created_at, done_at")
        self._add_task = sql.SQL("INSERT INTO {} (text) VALUES (%s) RETURNING {}").format(tasks, cols)
        self._open = sql.SQL(
            "SELECT {} FROM {} WHERE NOT done ORDER BY id LIMIT %s"
        ).format(cols, tasks)
        self._get = sql.SQL("SELECT {} FROM {} WHERE id = %s").format(cols, tasks)
        # "AND NOT done" se dobara /done karne par done_at nahi badalta.
        self._done = sql.SQL(
            "UPDATE {} SET done = true, done_at = now() WHERE id = %s AND NOT done RETURNING {}"
        ).format(tasks, cols)
        self._add_note = sql.SQL(
            "INSERT INTO {} (text) VALUES (%s) RETURNING id, text, created_at"
        ).format(notes)
        self._notes = sql.SQL(
            "SELECT id, text, created_at FROM {} ORDER BY id DESC LIMIT %s"
        ).format(notes)

    async def _one(self, query, params):
        async with self._pool.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            await cur.execute(query, params)
            return await cur.fetchone()

    async def _all(self, query, params):
        async with self._pool.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            await cur.execute(query, params)
            return await cur.fetchall()

    async def add_task(self, text: str) -> TaskItem:
        return TaskItem(**await self._one(self._add_task, (text,)))

    async def open_tasks(self, limit: int = 50) -> list[TaskItem]:
        return [TaskItem(**r) for r in await self._all(self._open, (limit,))]

    async def get_task(self, task_id: int) -> TaskItem | None:
        row = await self._one(self._get, (task_id,))
        return TaskItem(**row) if row else None

    async def mark_done(self, task_id: int) -> TaskItem | None:
        row = await self._one(self._done, (task_id,))
        return TaskItem(**row) if row else None

    async def add_note(self, text: str) -> NoteItem:
        return NoteItem(**await self._one(self._add_note, (text,)))

    async def recent_notes(self, limit: int = 10) -> list[NoteItem]:
        return [NoteItem(**r) for r in await self._all(self._notes, (limit,))]
