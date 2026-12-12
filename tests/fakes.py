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
from app.rag.repo import DocumentRecord, SearchHit, storage_path_for


# ---------- PDF ----------
def make_pdf(pages: list[str]) -> bytes:
    """Har string ek page. Asli PDF banata hai jo pypdf padh sake."""
    objs: list[bytes] = []
    n = len(pages)
    page_ids = [3 + i * 2 for i in range(n)]
    font_id = 3 + n * 2
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join(f"{p} 0 R" for p in page_ids)
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode())
    for i, text in enumerate(pages):
        content_id = page_ids[i] + 1
        objs.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R >>".encode()
        )
        lines = []
        y = 740
        for line in text.split("\n"):
            safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            lines.append(f"BT /F1 11 Tf 40 {y} Td ({safe}) Tj ET")
            y -= 14
        stream = "\n".join(lines).encode("latin-1")
        objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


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

    async def create_document(self, owner_id, filename, sha256, size_bytes):
        doc_id = str(uuid.uuid4())
        self.docs[doc_id] = dict(
            id=doc_id, owner_id=owner_id, filename=filename, sha256=sha256,
            size_bytes=size_bytes, status="processing", error=None, page_count=None,
            chunk_count=0, storage_path=storage_path_for(owner_id, doc_id), created_at=None,
        )
        return self._rec(self.docs[doc_id])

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
