"""Phase 2 tests ke fakes: memory wala DB, Storage, embedder, model aur PDF banane wala helper.

Inmein internet, Supabase ya Gemini kuch nahi chahiye.
"""

from __future__ import annotations

import hashlib
import math
import re
import uuid
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.rag.chunk import Chunk
from app.rag.embed import EMBEDDING_DIM, EmbedError
from app.rag.repo import DocumentRecord, SearchHit, drive_path_for, storage_path_for


# ---------- PDF ----------
# PDF banane wala helper ab app/evals/sample.py mein hai (eval bhi use karta hai).
from app.evals.sample import make_pdf  # noqa: E402,F401


# ---------- Embedder ----------
class FakeEmbedder:
    """Shabdon ko hash karke vector: same shabd = paas-paas vectors."""

    def __init__(self, fail: bool = False):
        self.fail = fail
        self.calls = 0

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * EMBEDDING_DIM
        for word in re.findall(r"\w+", text.lower()):
            h = int(hashlib.md5(word.encode()).hexdigest(), 16)
            v[h % EMBEDDING_DIM] += 1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        if self.fail:
            raise EmbedError("Aaj ki embedding limit poori ho gayi. Kal try karo.")
        return [self._vec(t) for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        self.calls += 1
        if self.fail:
            raise EmbedError("Aaj ki embedding limit poori ho gayi. Kal try karo.")
        return self._vec(text)


# ---------- Storage ----------
class MemoryStorage:
    def __init__(self):
        self.files: dict[str, bytes] = {}

    async def ensure_bucket(self) -> None:
        return None

    async def upload(self, path: str, data: bytes, content_type: str) -> None:
        self.files[path] = data

    async def delete(self, path: str) -> None:
        self.files.pop(path, None)


# ---------- Repo ----------
class MemoryDocRepo:
    def __init__(self):
        self.docs: dict[str, dict[str, Any]] = {}
        self.chunks: dict[str, list[tuple[Chunk, list[float]]]] = {}

    def _rec(self, d: dict) -> DocumentRecord:
        return DocumentRecord(**{k: v for k, v in d.items() if k != "owner_id"})

    async def count_documents(self, owner_id):
        return sum(1 for d in self.docs.values() if d["owner_id"] == owner_id)

    async def find_by_hash(self, owner_id, sha256):
        for d in self.docs.values():
            if d["owner_id"] == owner_id and d["sha256"] == sha256:
                return self._rec(d)
        return None

    async def create_document(self, owner_id, filename, sha256, size_bytes, *,
                              source="upload", drive_file_id=None, drive_md5=None):
        assert not any(  # asli DB ka UNIQUE (owner_id, sha256)
            d["owner_id"] == owner_id and d["sha256"] == sha256 for d in self.docs.values()
        )
        doc_id = str(uuid.uuid4())
        path = drive_path_for(drive_file_id) if drive_file_id else storage_path_for(owner_id, doc_id)
        self.docs[doc_id] = dict(
            id=doc_id, owner_id=owner_id, filename=filename, sha256=sha256,
            size_bytes=size_bytes, status="processing", error=None, page_count=None,
            chunk_count=0, storage_path=path, created_at=None,
            source=source, drive_file_id=drive_file_id, drive_md5=drive_md5,
        )
        return self._rec(self.docs[doc_id])

    async def find_by_drive_id(self, owner_id, drive_file_id):
        for d in self.docs.values():
            if d["owner_id"] == owner_id and d["drive_file_id"] == drive_file_id:
                return self._rec(d)
        return None

    async def reset_for_drive(self, owner_id, doc_id, *, filename, sha256, size_bytes, drive_md5):
        self.chunks.pop(doc_id, None)
        self.docs[doc_id].update(
            status="processing", error=None, filename=filename, sha256=sha256,
            size_bytes=size_bytes, drive_md5=drive_md5, chunk_count=0, page_count=None,
        )

    async def rename(self, owner_id, doc_id, filename):
        self.docs[doc_id]["filename"] = filename

    async def mark_processing(self, owner_id, doc_id, filename):
        self.chunks.pop(doc_id, None)
        self.docs[doc_id].update(status="processing", error=None, filename=filename, chunk_count=0)

    async def finish(self, owner_id, doc_id, status, *, page_count=None, error=None,
                     chunks=None, vectors=None):
        chunks, vectors = chunks or [], vectors or []
        assert len(chunks) == len(vectors)
        self.chunks[doc_id] = list(zip(chunks, vectors))
        self.docs[doc_id].update(
            status=status, error=error, page_count=page_count, chunk_count=len(chunks)
        )

    async def list_documents(self, owner_id):
        return [self._rec(d) for d in self.docs.values() if d["owner_id"] == owner_id]

    async def get_document(self, owner_id, doc_id):
        d = self.docs.get(doc_id)
        return self._rec(d) if d and d["owner_id"] == owner_id else None

    async def delete_document(self, owner_id, doc_id):
        self.docs.pop(doc_id, None)
        self.chunks.pop(doc_id, None)

    async def search(self, owner_id, vector, k):
        hits = []
        for doc_id, items in self.chunks.items():
            d = self.docs[doc_id]
            if d["owner_id"] != owner_id or d["status"] != "ready":
                continue
            for c, v in items:
                score = sum(a * b for a, b in zip(vector, v))
                hits.append(SearchHit(doc_id, d["filename"], c.page, c.text, score))
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:k]


# ---------- Google Drive ----------
class FakeDrive:
    """Google Drive ki jagah: memory mein ek folder."""

    def __init__(self, folder_name="Agent PDFs", email="robot@proj.iam.gserviceaccount.com"):
        from app.drive.client import DriveFolder

        self.folder_obj = DriveFolder(id="FOLDER123456", name=folder_name)
        self.email = email
        self.files: dict[str, tuple[str, bytes]] = {}  # id -> (naam, bytes)
        self.downloads: list[str] = []
        self.error: str | None = None

    def put(self, file_id: str, name: str, data: bytes) -> None:
        self.files[file_id] = (name, data)

    async def account_email(self):
        return self.email

    async def folder(self, folder_id):
        from app.drive.client import DriveError

        if self.error:
            raise DriveError(self.error)
        return self.folder_obj

    async def list_pdfs(self, folder_id):
        from app.drive.client import DriveFile

        return [
            DriveFile(id=fid, name=name, md5=hashlib.md5(data).hexdigest(),
                      size=len(data), modified_time=None)
            for fid, (name, data) in sorted(self.files.items(), key=lambda kv: kv[1][0])
        ]

    async def download(self, file_id, max_bytes):
        self.downloads.append(file_id)
        return self.files[file_id][1]


# ---------- Model ----------
class ScriptedChatModel(BaseChatModel):
    """Har call par list ka agla AIMessage lautata hai (tool_calls ke saath bhi)."""

    replies: list[AIMessage]
    seen: list[list[BaseMessage]] = []

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.seen.append(list(messages))
        msg = self.replies.pop(0)
        return ChatResult(generations=[ChatGeneration(message=msg)])


# ---------- Web search ----------
class FakeWeb:
    """Tavily ki jagah: har query par ek nakli link."""

    def __init__(self, fail: bool = False):
        self.fail = fail
        self.queries: list[str] = []
        self.news_flags: list[bool] = []

    async def search(self, query: str, *, news: bool = False):
        from app.web.search import WebHit, WebSearchError

        self.queries.append(query)
        self.news_flags.append(news)
        if self.fail:
            raise WebSearchError("Tavily ki is mahine ki free limit poori ho gayi.")
        return [WebHit(title="Example news", url="https://example.com/news", text=f"web par: {query}", score=0.8)]
