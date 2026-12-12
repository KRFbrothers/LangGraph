"""PDF ka poora kaam ek jagah: upload -> save -> text -> tukde -> vectors -> DB.

Cloud Run par CPU sirf request ke dauraan milta hai, isliye processing
upload request ke andar hi hoti hai (background mein nahi). 20 MB tak ki
PDF ke liye ye kaafi hai.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from dataclasses import dataclass

from app.rag.chunk import chunk_pages
from app.rag.embed import Embedder, EmbedError
from app.rag.extract import NotAPdf, extract_pages, looks_like_pdf
from app.rag.repo import DocRepo, DocumentRecord, SearchHit
from app.rag.storage import FileStorage, StorageError

log = logging.getLogger(__name__)


class UploadRejected(Exception):
    """User ko dikhane layak wajah (galat file, bahut badi, limit poori)."""


@dataclass
class UploadResult:
    document: DocumentRecord
    duplicate: bool = False


def safe_filename(name: str | None) -> str:
    name = (name or "document.pdf").replace("\\", "/").split("/")[-1]
    name = re.sub(r"[\x00-\x1f]", "", name).strip() or "document.pdf"
    return name[:200]


class DocService:
    def __init__(
        self,
        repo: DocRepo,
        storage: FileStorage,
        embedder: Embedder,
        *,
        owner_id: str = "owner",
        max_upload_bytes: int = 20 * 1024 * 1024,
        max_documents: int = 100,
        chunk_chars: int = 3500,
        chunk_overlap_chars: int = 400,
        top_k: int = 5,
    ) -> None:
        self.repo = repo
        self.storage = storage
        self.embedder = embedder
        self.owner_id = owner_id
        self.max_upload_bytes = max_upload_bytes
        self.max_documents = max_documents
        self.chunk_chars = chunk_chars
        self.chunk_overlap_chars = chunk_overlap_chars
        self.top_k = top_k

    async def upload(self, filename: str | None, data: bytes) -> UploadResult:
        name = safe_filename(filename)
        if not data:
            raise UploadRejected("File khaali hai.")
        if len(data) > self.max_upload_bytes:
            mb = self.max_upload_bytes // (1024 * 1024)
            raise UploadRejected(f"File {mb} MB se badi hai.")
        if not looks_like_pdf(data):
            raise UploadRejected("Sirf PDF file chalegi.")

        sha = hashlib.sha256(data).hexdigest()
        existing = await self.repo.find_by_hash(self.owner_id, sha)
        if existing and existing.status in ("ready", "no_text"):
            return UploadResult(existing, duplicate=True)

        if existing:  # pehle fail hui ya beech mein ruk gayi thi: dobara try
            doc = existing
            await self.repo.mark_processing(self.owner_id, doc.id, name)
        else:
            if await self.repo.count_documents(self.owner_id) >= self.max_documents:
                raise UploadRejected(
                    f"{self.max_documents} PDFs ki limit poori. Purani PDF delete karo."
                )
            doc = await self.repo.create_document(self.owner_id, name, sha, len(data))

        try:
            await self.storage.upload(doc.storage_path, data, "application/pdf")
            pages = await asyncio.to_thread(extract_pages, data)
            chunks = chunk_pages(pages, self.chunk_chars, self.chunk_overlap_chars)
            if not chunks:
                await self.repo.finish(
                    self.owner_id, doc.id, "no_text", page_count=len(pages),
                    error="PDF mein text nahi mila (scanned/photo PDF ho sakti hai).",
                )
            else:
                vectors = await self.embedder.embed_documents([c.text for c in chunks])
                await self.repo.finish(
                    self.owner_id, doc.id, "ready", page_count=len(pages),
                    chunks=chunks, vectors=vectors,
                )
        except (NotAPdf, EmbedError, StorageError) as exc:
            await self.repo.finish(self.owner_id, doc.id, "failed", error=str(exc))
        except Exception:
            log.exception("upload processing failed for %s", doc.id)
            await self.repo.finish(
                self.owner_id, doc.id, "failed", error="Processing mein error. Logs dekho."
            )
        updated = await self.repo.get_document(self.owner_id, doc.id)
        return UploadResult(updated or doc)

    async def list(self) -> list[DocumentRecord]:
        return await self.repo.list_documents(self.owner_id)

    async def delete(self, doc_id: str) -> bool:
        doc = await self.repo.get_document(self.owner_id, doc_id)
        if doc is None:
            return False
        try:
            await self.storage.delete(doc.storage_path)
        except StorageError:
            log.warning("storage delete failed for %s; DB row phir bhi hata rahe hain", doc_id)
        await self.repo.delete_document(self.owner_id, doc_id)
        return True

    async def search(self, query: str, k: int | None = None) -> list[SearchHit]:
        query = query.strip()
        if not query:
            return []
        vector = await self.embedder.embed_query(query)
        return await self.repo.search(self.owner_id, vector, k or self.top_k)

    async def search_as_text(self, query: str) -> str:
        """Graph ke tool ke liye: model ko padhne layak text, source ke saath."""
        try:
            hits = await self.search(query)
        except EmbedError as exc:
            return f"PDF search abhi nahi ho paya: {exc}"
        if not hits:
            return "Tumhari PDFs mein is sawaal se juda kuch nahi mila."
        parts = [
            f"[Source {i}: {h.filename}, page {h.page}, match {h.score:.2f}]\n{h.text}"
            for i, h in enumerate(hits, start=1)
        ]
        return "\n\n".join(parts)
