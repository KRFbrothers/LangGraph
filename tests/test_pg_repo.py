"""Asli Postgres + pgvector ke saath repo test.

Sirf tab chalta hai jab TEST_DATABASE_URL set ho (local Postgres jisme
pgvector installed ho). Normal `pytest` mein skip hota hai.
"""

import os
import uuid

import pytest

from app.rag.chunk import Chunk
from app.rag.embed import EMBEDDING_DIM

DB_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DB_URL, reason="TEST_DATABASE_URL set nahi")


def vec(i):
    v = [0.0] * EMBEDDING_DIM
    v[i] = 1.0
    return v


@pytest.fixture
async def pool():
    from app.config import Settings
    from app.db.pool import ensure_schema, make_pool
    from app.rag.repo import ensure_rag_schema

    s = Settings(
        database_url=DB_URL, gemini_api_key="x", owner_email="o@e.com",
        owner_api_key="k", jwt_secret="j" * 32, _env_file=None,
    )
    p = make_pool(s)
    await p.open()
    await ensure_schema(p, s.db_schema)
    await ensure_rag_schema(p)
    await ensure_rag_schema(p)  # dobara chalane par bhi kuch na toote
    yield p
    async with p.connection() as conn:
        await conn.execute("DELETE FROM rag.documents")
    await p.close()


async def test_repo_roundtrip_and_search(pool):
    from app.rag.repo import PostgresDocRepo

    repo = PostgresDocRepo(pool)
    owner = "owner"
    sha = uuid.uuid4().hex
    doc = await repo.create_document(owner, "report.pdf", sha, 123)
    assert doc.status == "processing" and doc.storage_path == f"owner/{doc.id}.pdf"
    assert (await repo.find_by_hash(owner, sha)).id == doc.id
    assert await repo.count_documents(owner) == 1

    chunks = [Chunk(1, 0, "intro"), Chunk(2, 1, "budget 5 lakh")]
    await repo.finish(owner, doc.id, "ready", page_count=2, chunks=chunks, vectors=[vec(0), vec(1)])
    got = await repo.get_document(owner, doc.id)
    assert got.status == "ready" and got.chunk_count == 2 and got.page_count == 2

    hits = await repo.search(owner, vec(1), 5)
    assert hits[0].page == 2 and hits[0].filename == "report.pdf"
    assert hits[0].score == pytest.approx(1.0)
    assert await repo.search("someone-else", vec(1), 5) == []

    # dobara process: purane tukde hat jaate hain
    await repo.mark_processing(owner, doc.id, "report-v2.pdf")
    assert (await repo.get_document(owner, doc.id)).status == "processing"
    assert await repo.search(owner, vec(1), 5) == []  # processing wali search mein nahi

    await repo.finish(owner, doc.id, "failed", error="x")
    assert (await repo.list_documents(owner))[0].error == "x"

    await repo.delete_document(owner, doc.id)
    assert await repo.get_document(owner, doc.id) is None
    assert await repo.get_document(owner, "not-a-uuid") is None


async def test_drive_columns_and_methods(pool):
    from app.rag.repo import PostgresDocRepo

    repo = PostgresDocRepo(pool)
    owner = "owner"
    doc = await repo.create_document(
        owner, "d.pdf", uuid.uuid4().hex, 10, source="drive", drive_file_id="f1", drive_md5="m1"
    )
    assert doc.source == "drive" and doc.storage_path == "drive:f1" and doc.drive_md5 == "m1"
    assert (await repo.find_by_drive_id(owner, "f1")).id == doc.id
    assert await repo.find_by_drive_id(owner, "nope") is None

    await repo.finish(owner, doc.id, "ready", page_count=1, chunks=[Chunk(1, 0, "x")], vectors=[vec(0)])
    new_sha = uuid.uuid4().hex
    await repo.reset_for_drive(owner, doc.id, filename="d2.pdf", sha256=new_sha, size_bytes=20, drive_md5="m2")
    got = await repo.get_document(owner, doc.id)
    assert (got.status, got.filename, got.sha256, got.drive_md5, got.chunk_count) == (
        "processing", "d2.pdf", new_sha, "m2", 0)
    await repo.rename(owner, doc.id, "d3.pdf")
    assert (await repo.get_document(owner, doc.id)).filename == "d3.pdf"

    # ek Drive file sirf ek baar
    import psycopg
    with pytest.raises(psycopg.errors.UniqueViolation):
        await repo.create_document(owner, "dup.pdf", uuid.uuid4().hex, 1, source="drive", drive_file_id="f1")

    up = await repo.create_document(owner, "u.pdf", uuid.uuid4().hex, 5)
    assert up.source == "upload" and up.drive_file_id is None
