"""rag schema: PDFs ki list (documents) aur unke tukde + vectors (chunks).

Tables startup par khud banti hain (CREATE ... IF NOT EXISTS), isliye
dobara chalane par kuch nahi tootta. pgvector extension chahiye; Supabase
mein Database > Extensions > "vector" on karo (app khud bhi try karta hai).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import psycopg
from psycopg_pool import AsyncConnectionPool

from app.rag.chunk import Chunk
from app.rag.embed import EMBEDDING_DIM

STATUSES = ("processing", "ready", "failed", "no_text")


class VectorExtensionMissing(Exception):
    pass


@dataclass
class DocumentRecord:
    id: str
    filename: str
    sha256: str
    size_bytes: int
    status: str
    error: str | None
    page_count: int | None
    chunk_count: int
    storage_path: str
    created_at: datetime | None = None
    source: str = "upload"  # upload = Supabase Storage mein, drive = Google Drive folder se
    drive_file_id: str | None = None
    drive_md5: str | None = None  # Drive ka checksum: badle to file badli hai


@dataclass
class SearchHit:
    document_id: str
    filename: str
    page: int
    text: str
    score: float  # 1 = bilkul same matlab, 0 = koi rishta nahi


class DocRepo(Protocol):
    async def count_documents(self, owner_id: str) -> int: ...
    async def find_by_hash(self, owner_id: str, sha256: str) -> DocumentRecord | None: ...
    async def create_document(
        self,
        owner_id: str,
        filename: str,
        sha256: str,
        size_bytes: int,
        *,
        source: str = "upload",
        drive_file_id: str | None = None,
        drive_md5: str | None = None,
    ) -> DocumentRecord: ...
    async def mark_processing(self, owner_id: str, doc_id: str, filename: str) -> None: ...
    async def find_by_drive_id(self, owner_id: str, drive_file_id: str) -> DocumentRecord | None: ...
    async def reset_for_drive(
        self, owner_id: str, doc_id: str, *, filename: str, sha256: str,
        size_bytes: int, drive_md5: str | None,
    ) -> None: ...
    async def rename(self, owner_id: str, doc_id: str, filename: str) -> None: ...
    async def finish(
        self,
        owner_id: str,
        doc_id: str,
        status: str,
        *,
        page_count: int | None = None,
        error: str | None = None,
        chunks: list[Chunk] | None = None,
        vectors: list[list[float]] | None = None,
    ) -> None: ...
    async def list_documents(self, owner_id: str) -> list[DocumentRecord]: ...
    async def get_document(self, owner_id: str, doc_id: str) -> DocumentRecord | None: ...
    async def delete_document(self, owner_id: str, doc_id: str) -> None: ...
    async def search(self, owner_id: str, vector: list[float], k: int) -> list[SearchHit]: ...


def storage_path_for(owner_id: str, doc_id: str) -> str:
    return f"{owner_id}/{doc_id}.pdf"


def drive_path_for(drive_file_id: str) -> str:
    # Drive wali file Supabase Storage mein nahi hoti; ye sirf pehchaan hai.
    return f"drive:{drive_file_id}"


def vector_literal(vector: list[float]) -> str:
    # pgvector text format: [0.1,0.2,...]
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


SCHEMA_SQL = f"""
CREATE SCHEMA IF NOT EXISTS rag;

CREATE TABLE IF NOT EXISTS rag.documents (
    id uuid PRIMARY KEY,
    owner_id text NOT NULL,
    filename text NOT NULL,
    sha256 text NOT NULL,
    size_bytes bigint NOT NULL,
    storage_path text NOT NULL,
    status text NOT NULL CHECK (status IN {STATUSES!r}),
    error text,
    page_count int,
    chunk_count int NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (owner_id, sha256)
);

CREATE TABLE IF NOT EXISTS rag.chunks (
    id bigserial PRIMARY KEY,
    document_id uuid NOT NULL REFERENCES rag.documents(id) ON DELETE CASCADE,
    owner_id text NOT NULL,
    page int NOT NULL,
    chunk_index int NOT NULL,
    content text NOT NULL,
    embedding vector({EMBEDDING_DIM}) NOT NULL
);

CREATE INDEX IF NOT EXISTS chunks_document_idx ON rag.chunks (document_id);
CREATE INDEX IF NOT EXISTS chunks_embedding_hnsw
    ON rag.chunks USING hnsw (embedding vector_cosine_ops);

-- Google Drive folder wali PDFs (purani tables par bhi ye columns jud jaate hain)
ALTER TABLE rag.documents ADD COLUMN IF NOT EXISTS source text NOT NULL DEFAULT 'upload';
ALTER TABLE rag.documents ADD COLUMN IF NOT EXISTS drive_file_id text;
ALTER TABLE rag.documents ADD COLUMN IF NOT EXISTS drive_md5 text;
CREATE UNIQUE INDEX IF NOT EXISTS documents_drive_file_idx
    ON rag.documents (owner_id, drive_file_id) WHERE drive_file_id IS NOT NULL;

-- Supabase ki public API is schema ko nahi dikhati; RLS ek aur taala hai.
-- App table ka owner hai, isliye uske queries par RLS asar nahi karta.
ALTER TABLE rag.documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE rag.chunks ENABLE ROW LEVEL SECURITY;
"""


def schema_statements() -> list[str]:
    lines = [ln for ln in SCHEMA_SQL.splitlines() if not ln.strip().startswith("--")]
    return [st.strip() for st in "\n".join(lines).split(";") if st.strip()]


async def ensure_vector_extension(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        if await cur.fetchone():
            return
        try:
            async with conn.transaction():
                await conn.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA extensions")
        except psycopg.Error as exc:
            raise VectorExtensionMissing(
                "pgvector extension on nahi hai. Supabase > Database > Extensions > 'vector' on karo."
            ) from exc


async def ensure_rag_schema(pool: AsyncConnectionPool) -> None:
    await ensure_vector_extension(pool)
    async with pool.connection() as conn:
        async with conn.transaction():
            # Ek-ek statement alag chalao: pool prepared statements use karta hai,
            # aur prepared statement mein kai commands ek saath nahi chalte.
            for statement in schema_statements():
                await conn.execute(statement)


_DOC_COLS = (
    "id::text AS id, filename, sha256, size_bytes, status, error, page_count, "
    "chunk_count, storage_path, created_at, source, drive_file_id, drive_md5"
)


class PostgresDocRepo:
    def __init__(self, pool: AsyncConnectionPool):
        self._pool = pool

    async def count_documents(self, owner_id: str) -> int:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "SELECT count(*) AS n FROM rag.documents WHERE owner_id = %s", (owner_id,)
            )
            return int((await cur.fetchone())["n"])

    async def find_by_hash(self, owner_id: str, sha256: str) -> DocumentRecord | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                f"SELECT {_DOC_COLS} FROM rag.documents WHERE owner_id = %s AND sha256 = %s",
                (owner_id, sha256),
            )
            row = await cur.fetchone()
            return DocumentRecord(**row) if row else None

    async def create_document(
        self,
        owner_id: str,
        filename: str,
        sha256: str,
        size_bytes: int,
        *,
        source: str = "upload",
        drive_file_id: str | None = None,
        drive_md5: str | None = None,
    ) -> DocumentRecord:
        doc_id = str(uuid.uuid4())
        path = drive_path_for(drive_file_id) if drive_file_id else storage_path_for(owner_id, doc_id)
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                f"""INSERT INTO rag.documents
                    (id, owner_id, filename, sha256, size_bytes, storage_path, status,
                     source, drive_file_id, drive_md5)
                    VALUES (%s, %s, %s, %s, %s, %s, 'processing', %s, %s, %s)
                    RETURNING {_DOC_COLS}""",
                (doc_id, owner_id, filename, sha256, size_bytes, path,
                 source, drive_file_id, drive_md5),
            )
            return DocumentRecord(**(await cur.fetchone()))

    async def find_by_drive_id(self, owner_id: str, drive_file_id: str) -> DocumentRecord | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                f"SELECT {_DOC_COLS} FROM rag.documents WHERE owner_id = %s AND drive_file_id = %s",
                (owner_id, drive_file_id),
            )
            row = await cur.fetchone()
            return DocumentRecord(**row) if row else None

    async def reset_for_drive(
        self, owner_id: str, doc_id: str, *, filename: str, sha256: str,
        size_bytes: int, drive_md5: str | None,
    ) -> None:
        """Drive mein file badli: purane tukde hatao, naye hash ke saath dobara process."""
        async with self._pool.connection() as conn:
            async with conn.transaction():
                await conn.execute("DELETE FROM rag.chunks WHERE document_id = %s", (doc_id,))
                await conn.execute(
                    """UPDATE rag.documents SET status = 'processing', error = NULL,
                       filename = %s, sha256 = %s, size_bytes = %s, drive_md5 = %s,
                       chunk_count = 0, page_count = NULL, updated_at = now()
                       WHERE id = %s AND owner_id = %s""",
                    (filename, sha256, size_bytes, drive_md5, doc_id, owner_id),
                )

    async def rename(self, owner_id: str, doc_id: str, filename: str) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE rag.documents SET filename = %s, updated_at = now() "
                "WHERE id = %s AND owner_id = %s",
                (filename, doc_id, owner_id),
            )

    async def mark_processing(self, owner_id: str, doc_id: str, filename: str) -> None:
        async with self._pool.connection() as conn:
            async with conn.transaction():
                await conn.execute("DELETE FROM rag.chunks WHERE document_id = %s", (doc_id,))
                await conn.execute(
                    """UPDATE rag.documents SET status = 'processing', error = NULL,
                       filename = %s, chunk_count = 0, updated_at = now()
                       WHERE id = %s AND owner_id = %s""",
                    (filename, doc_id, owner_id),
                )

    async def finish(
        self,
        owner_id: str,
        doc_id: str,
        status: str,
        *,
        page_count: int | None = None,
        error: str | None = None,
        chunks: list[Chunk] | None = None,
        vectors: list[list[float]] | None = None,
    ) -> None:
        chunks = chunks or []
        vectors = vectors or []
        if len(chunks) != len(vectors):
            raise ValueError("chunks aur vectors ki ginti barabar honi chahiye")
        async with self._pool.connection() as conn:
            async with conn.transaction():
                await conn.execute("DELETE FROM rag.chunks WHERE document_id = %s", (doc_id,))
                if chunks:
                    async with conn.cursor() as cur:
                        await cur.executemany(
                            """INSERT INTO rag.chunks
                               (document_id, owner_id, page, chunk_index, content, embedding)
                               VALUES (%s, %s, %s, %s, %s, %s::vector)""",
                            [
                                (doc_id, owner_id, c.page, c.index, c.text, vector_literal(v))
                                for c, v in zip(chunks, vectors)
                            ],
                        )
                await conn.execute(
                    """UPDATE rag.documents SET status = %s, error = %s, page_count = %s,
                       chunk_count = %s, updated_at = now()
                       WHERE id = %s AND owner_id = %s""",
                    (status, error, page_count, len(chunks), doc_id, owner_id),
                )

    async def list_documents(self, owner_id: str) -> list[DocumentRecord]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                f"SELECT {_DOC_COLS} FROM rag.documents WHERE owner_id = %s ORDER BY created_at DESC",
                (owner_id,),
            )
            return [DocumentRecord(**r) for r in await cur.fetchall()]

    async def get_document(self, owner_id: str, doc_id: str) -> DocumentRecord | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                f"SELECT {_DOC_COLS} FROM rag.documents WHERE owner_id = %s AND id::text = %s",
                (owner_id, doc_id),
            )
            row = await cur.fetchone()
            return DocumentRecord(**row) if row else None

    async def delete_document(self, owner_id: str, doc_id: str) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "DELETE FROM rag.documents WHERE owner_id = %s AND id::text = %s",
                (owner_id, doc_id),
            )

    async def search(self, owner_id: str, vector: list[float], k: int) -> list[SearchHit]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """SELECT c.document_id::text AS document_id, d.filename, c.page,
                          c.content AS text, 1 - (c.embedding <=> %s::vector) AS score
                   FROM rag.chunks c JOIN rag.documents d ON d.id = c.document_id
                   WHERE c.owner_id = %s AND d.status = 'ready'
                   ORDER BY c.embedding <=> %s::vector
                   LIMIT %s""",
                (vector_literal(vector), owner_id, vector_literal(vector), k),
            )
            return [
                SearchHit(
                    document_id=r["document_id"],
                    filename=r["filename"],
                    page=r["page"],
                    text=r["text"],
                    score=float(r["score"]),
                )
                for r in await cur.fetchall()
            ]
