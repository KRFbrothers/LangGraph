"""Phase 5B: write_actions ledger. Har Gmail draft / Calendar event ka "sach" yahi table hai.

    langgraph.write_actions
    action_id            | thread_id | kind           | status  | expires_at | ...
    ---------------------+-----------+----------------+---------+------------+----
    k3v0a9...(20 akshar) | web-uuid  | gmail_draft    | pending | +15 min    |

Simple shabdon mein:
- /mail ya /event aaya to ek row banti hai, status "pending".
- Approve = ek atomic UPDATE ... WHERE status = 'pending' AND expires_at > now().
  Do baar Approve dabao (double-tap, do tab, retry) to bhi sirf pehla jeet-ta hai.
  Doosre ko 0 rows milte hain, aur wo Google ko touch nahi karta.
- Status sirf aage badhta hai:
    pending -> approved | rejected | expired | superseded
    approved -> executing -> done | failed
- Ek chat (thread) mein ek waqt par ek hi khula action (partial unique index).

Table app startup par khud banti hai (tasks table jaisi). Hath se SQL chalane ki zaroorat nahi.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Callable, Protocol

from psycopg import errors as pg_errors
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

KINDS = ("gmail_draft", "calendar_event")
STATUSES = (
    "pending", "approved", "rejected", "expired", "superseded", "executing", "done", "failed",
)
OPEN_STATUSES = ("pending", "approved", "executing")
# Google event id ka rule (base32hex): sirf a-v aur 0-9. 20 akshar = event id bhi yahi.
ID_ALPHABET = "abcdefghijklmnopqrstuv0123456789"
ID_LEN = 20
# approved/executing par itni der atka row (server beech mein band hua) = failed maan lo,
# warna us chat mein naya /mail kabhi nahi banega (unique index).
STALE_MINUTES = 10
STALE_ERROR = "Beech mein ruk gaya (server restart?). Pakka nahi pata bana ya nahi: Gmail Drafts / Calendar dekh lo."


def _now() -> datetime:
    return datetime.now(timezone.utc)


def new_action_id() -> str:
    """20 akshar, secrets se (andaza nahi lag sakta)."""
    return "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LEN))


def payload_hash(payload: dict) -> str:
    """Payload ka sha256. Keys sort karke, taaki DB se wapas aane par bhi same hash."""
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class ActionOpen(Exception):
    """Is chat mein pehle se ek khula (pending/approved/executing) action hai."""


@dataclass
class WriteAction:
    action_id: str
    thread_id: str
    client: str
    kind: str
    payload: dict
    payload_hash: str
    status: str = "pending"
    created_at: datetime = field(default_factory=_now)
    expires_at: datetime = field(default_factory=_now)
    decided_at: datetime | None = None
    decided_via: str | None = None
    result: str | None = None
    error: str | None = None
    tg_chat_id: int | None = None
    tg_message_id: int | None = None


class ApprovalStore(Protocol):
    async def create(self, *, action_id: str, thread_id: str, client: str, kind: str,
                     payload: dict, ttl_minutes: int) -> WriteAction: ...
    async def get(self, action_id: str) -> WriteAction | None: ...
    async def claim(self, action_id: str, thread_id: str, new_status: str,
                    via: str) -> WriteAction | None: ...
    async def expire(self, action_id: str, thread_id: str) -> WriteAction | None: ...
    async def start_execute(self, action_id: str) -> WriteAction | None: ...
    async def finish(self, action_id: str, *, ok: bool, result: str | None = None,
                     error: str | None = None) -> WriteAction | None: ...
    async def close_pending(self, thread_id: str) -> list[WriteAction]: ...
    async def set_telegram(self, action_id: str, chat_id: int,
                           message_id: int) -> WriteAction | None: ...


class InMemoryApprovalStore:
    """Tests ke liye. Postgres wale jaise hi rules. clock badal kar expiry test hoti hai."""

    def __init__(self, clock: Callable[[], datetime] = _now):
        self.clock = clock
        self.rows: dict[str, WriteAction] = {}

    def _set(self, row: WriteAction, **changes) -> WriteAction:
        new = replace(row, **changes)
        self.rows[row.action_id] = new
        return new

    async def create(self, *, action_id, thread_id, client, kind, payload, ttl_minutes):
        if kind not in KINDS:
            raise ValueError(f"kind galat: {kind}")
        now = self.clock()
        for row in list(self.rows.values()):
            if (row.thread_id == thread_id and row.status in ("approved", "executing")
                    and row.decided_at and row.decided_at < now - timedelta(minutes=STALE_MINUTES)):
                self._set(row, status="failed", error=STALE_ERROR)
        if action_id in self.rows or any(
            r.thread_id == thread_id and r.status in OPEN_STATUSES for r in self.rows.values()
        ):
            raise ActionOpen(thread_id)
        row = WriteAction(
            action_id=action_id, thread_id=thread_id, client=client, kind=kind,
            payload=dict(payload), payload_hash=payload_hash(payload), created_at=now,
            expires_at=now + timedelta(minutes=ttl_minutes),
        )
        self.rows[action_id] = row
        return row

    async def get(self, action_id):
        return self.rows.get(action_id)

    async def claim(self, action_id, thread_id, new_status, via):
        if new_status not in ("approved", "rejected"):
            raise ValueError(new_status)
        row = self.rows.get(action_id)
        if (row is None or row.thread_id != thread_id or row.status != "pending"
                or not row.expires_at > self.clock()):
            return None
        return self._set(row, status=new_status, decided_at=self.clock(), decided_via=via)

    async def expire(self, action_id, thread_id):
        row = self.rows.get(action_id)
        if (row is None or row.thread_id != thread_id or row.status != "pending"
                or row.expires_at > self.clock()):
            return None
        return self._set(row, status="expired", decided_at=self.clock(), decided_via="system")

    async def start_execute(self, action_id):
        row = self.rows.get(action_id)
        if row is None or row.status != "approved":
            return None
        return self._set(row, status="executing")

    async def finish(self, action_id, *, ok, result=None, error=None):
        row = self.rows.get(action_id)
        if row is None or row.status not in ("approved", "executing"):
            return None
        return self._set(row, status="done" if ok else "failed", result=result, error=error)

    async def close_pending(self, thread_id):
        now = self.clock()
        return [
            self._set(r, status="superseded", decided_at=now, decided_via="system")
            for r in list(self.rows.values())
            if r.thread_id == thread_id and r.status == "pending"
        ]

    async def set_telegram(self, action_id, chat_id, message_id):
        row = self.rows.get(action_id)
        if row is None:
            return None
        return self._set(row, tg_chat_id=chat_id, tg_message_id=message_id)


def create_table_sql(schema: str) -> list[sql.Composed]:
    # Pool mein prepare_threshold=0 hai, isliye ek SQL mein ek hi statement.
    table = sql.Identifier(schema, "write_actions")
    return [
        sql.SQL(
            "CREATE TABLE IF NOT EXISTS {} ("
            "action_id TEXT PRIMARY KEY CHECK (action_id ~ '^[a-v0-9]{{20}}$'), "
            "thread_id TEXT NOT NULL, "
            "client TEXT NOT NULL, "
            "kind TEXT NOT NULL CHECK (kind IN ('gmail_draft', 'calendar_event')), "
            "payload JSONB NOT NULL, "
            "payload_hash TEXT NOT NULL, "
            "status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ("
            "'pending', 'approved', 'rejected', 'expired', 'superseded', "
            "'executing', 'done', 'failed')), "
            "created_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
            "expires_at TIMESTAMPTZ NOT NULL, "
            "decided_at TIMESTAMPTZ, "
            "decided_via TEXT, "
            "result TEXT, "
            "error TEXT, "
            "tg_chat_id BIGINT, "
            "tg_message_id BIGINT)"
        ).format(table),
        # Ek chat mein ek hi khula action. Index ka naam table ke schema mein hi banta hai.
        sql.SQL(
            "CREATE UNIQUE INDEX IF NOT EXISTS write_actions_one_open ON {} (thread_id) "
            "WHERE status IN ('pending', 'approved', 'executing')"
        ).format(table),
    ]


async def ensure_write_actions_table(pool, schema: str = "langgraph") -> None:
    """Table na ho to bana do. Dobara chalane par kuch nahi hota."""
    async with pool.connection() as conn:
        for stmt in create_table_sql(schema):
            await conn.execute(stmt)


_COLS = sql.SQL(
    "action_id, thread_id, client, kind, payload, payload_hash, status, created_at, "
    "expires_at, decided_at, decided_via, result, error, tg_chat_id, tg_message_id"
)


class PostgresApprovalStore:
    """Asli ledger. Har badlaav ek UPDATE ... WHERE status = <purana> RETURNING hai.

    0 rows = kisi aur ne pehle hi badal diya = Google ko touch mat karo.
    """

    def __init__(self, pool, schema: str = "langgraph"):
        self._pool = pool
        t = sql.Identifier(schema, "write_actions")
        self._stale = sql.SQL(
            "UPDATE {} SET status = 'failed', error = %s WHERE thread_id = %s "
            "AND status IN ('approved', 'executing') "
            "AND decided_at < now() - make_interval(mins => %s)"
        ).format(t)
        self._insert = sql.SQL(
            "INSERT INTO {} (action_id, thread_id, client, kind, payload, payload_hash, expires_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, now() + make_interval(mins => %s)) RETURNING {}"
        ).format(t, _COLS)
        self._get = sql.SQL("SELECT {} FROM {} WHERE action_id = %s").format(_COLS, t)
        self._claim = sql.SQL(
            "UPDATE {} SET status = %s, decided_at = now(), decided_via = %s "
            "WHERE action_id = %s AND thread_id = %s AND status = 'pending' "
            "AND expires_at > now() RETURNING {}"
        ).format(t, _COLS)
        self._expire = sql.SQL(
            "UPDATE {} SET status = 'expired', decided_at = now(), decided_via = 'system' "
            "WHERE action_id = %s AND thread_id = %s AND status = 'pending' "
            "AND expires_at <= now() RETURNING {}"
        ).format(t, _COLS)
        self._start = sql.SQL(
            "UPDATE {} SET status = 'executing' WHERE action_id = %s AND status = 'approved' "
            "RETURNING {}"
        ).format(t, _COLS)
        self._finish = sql.SQL(
            "UPDATE {} SET status = %s, result = %s, error = %s "
            "WHERE action_id = %s AND status IN ('approved', 'executing') RETURNING {}"
        ).format(t, _COLS)
        self._close = sql.SQL(
            "UPDATE {} SET status = 'superseded', decided_at = now(), decided_via = 'system' "
            "WHERE thread_id = %s AND status = 'pending' RETURNING {}"
        ).format(t, _COLS)
        # Phase 5C: Telegram preview ka message id, taaki baad mein uske buttons hata sakein.
        # Status nahi badalta, isliye ye approve/reject ke rules ko chhoota nahi.
        self._set_tg = sql.SQL(
            "UPDATE {} SET tg_chat_id = %s, tg_message_id = %s WHERE action_id = %s RETURNING {}"
        ).format(t, _COLS)

    async def _one(self, query, params) -> WriteAction | None:
        async with self._pool.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            await cur.execute(query, params)
            row = await cur.fetchone()
        return WriteAction(**row) if row else None

    async def create(self, *, action_id, thread_id, client, kind, payload, ttl_minutes):
        if kind not in KINDS:
            raise ValueError(f"kind galat: {kind}")
        async with self._pool.connection() as conn:
            await conn.execute(self._stale, (STALE_ERROR, thread_id, STALE_MINUTES))
            cur = conn.cursor(row_factory=dict_row)
            try:
                await cur.execute(self._insert, (
                    action_id, thread_id, client, kind, Jsonb(payload), payload_hash(payload),
                    ttl_minutes,
                ))
            except pg_errors.UniqueViolation as exc:
                raise ActionOpen(thread_id) from exc
            return WriteAction(**await cur.fetchone())

    async def get(self, action_id):
        return await self._one(self._get, (action_id,))

    async def claim(self, action_id, thread_id, new_status, via):
        if new_status not in ("approved", "rejected"):
            raise ValueError(new_status)
        return await self._one(self._claim, (new_status, via, action_id, thread_id))

    async def expire(self, action_id, thread_id):
        return await self._one(self._expire, (action_id, thread_id))

    async def start_execute(self, action_id):
        return await self._one(self._start, (action_id,))

    async def finish(self, action_id, *, ok, result=None, error=None):
        status = "done" if ok else "failed"
        return await self._one(self._finish, (status, result, error, action_id))

    async def close_pending(self, thread_id):
        async with self._pool.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            await cur.execute(self._close, (thread_id,))
            return [WriteAction(**r) for r in await cur.fetchall()]

    async def set_telegram(self, action_id, chat_id, message_id):
        return await self._one(self._set_tg, (chat_id, message_id, action_id))
