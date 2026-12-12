"""Google Drive folder ko search index ke saath milana (sync).

Ek sync mein:
1. Folder ki PDFs ki list lo (naam, Drive ka checksum md5).
2. Nayi PDF: download -> text -> tukde -> vectors -> DB. File Drive mein hi rehti hai,
   Supabase Storage mein copy NAHI banti.
3. Badli hui PDF (md5 alag): purane tukde hata kar dobara index.
4. Naam badla par content same: sirf naam update, koi Gemini call nahi.
5. Folder se hat gayi (ya Trash mein gayi) PDF: uska index DB se hatao.
   Drive mein kuch delete nahi hota; app Drive mein sirf padhta hai.

Cloud Run par CPU sirf request ke dauraan milta hai, isliye ek request mein
max `max_files_per_run` files process hoti hain. Baaki `remaining` mein aati
hain; test page ka button khud dobara chalata hai jab tak sab na ho jaaye.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import dataclass, field

from app.drive.client import DriveApi, DriveError, DriveFile
from app.rag.extract import looks_like_pdf
from app.rag.service import DocService, safe_filename

log = logging.getLogger(__name__)


class SyncBusy(Exception):
    pass


@dataclass
class SyncItem:
    name: str
    action: str  # added | updated | renamed | removed | failed | skipped
    note: str | None = None


@dataclass
class SyncResult:
    folder_name: str
    total_in_folder: int = 0
    added: int = 0
    updated: int = 0
    renamed: int = 0
    unchanged: int = 0
    removed: int = 0
    failed: int = 0
    skipped: int = 0
    remaining: int = 0  # abhi baaki; dobara sync chalao
    items: list[SyncItem] = field(default_factory=list)


class DriveSync:
    def __init__(
        self,
        drive: DriveApi,
        docs: DocService,
        folder_id: str,
        *,
        max_files_per_run: int = 5,
    ) -> None:
        self.drive = drive
        self.docs = docs
        self.folder_id = folder_id
        self.max_files_per_run = max_files_per_run
        self._lock = asyncio.Lock()

    @property
    def repo(self):
        return self.docs.repo

    @property
    def owner_id(self) -> str:
        return self.docs.owner_id

    async def status(self) -> dict:
        """Folder dikh raha hai ya nahi, aur kis email ke saath share karna hai."""
        email = await self.drive.account_email()
        try:
            folder = await self.drive.folder(self.folder_id)
            files = await self.drive.list_pdfs(self.folder_id)
        except DriveError as exc:
            reason = str(exc)
            if email:
                reason += f" Folder ko {email} ke saath Viewer share karo."
            return {"ok": False, "reason": reason, "service_account": email,
                    "folder_name": None, "pdfs_in_folder": None}
        return {"ok": True, "reason": None, "service_account": email,
                "folder_name": folder.name, "pdfs_in_folder": len(files)}

    async def sync(self) -> SyncResult:
        if self._lock.locked():
            raise SyncBusy("Drive sync pehle se chal raha hai. Thodi der baad dekho.")
        async with self._lock:
            return await self._sync()

    async def _sync(self) -> SyncResult:
        folder = await self.drive.folder(self.folder_id)  # DriveError upar jaata hai
        files = await self.drive.list_pdfs(self.folder_id)
        result = SyncResult(folder_name=folder.name, total_in_folder=len(files))

        # 1) Folder se hat gayi files ka index hatao (sirf jab list poori mili ho).
        in_folder = {f.id for f in files}
        for doc in await self.docs.list():
            if doc.source == "drive" and doc.drive_file_id not in in_folder:
                await self.repo.delete_document(self.owner_id, doc.id)
                result.removed += 1
                result.items.append(SyncItem(doc.filename, "removed", "Drive folder mein nahi rahi"))

        # 2) Nayi / badli files pehle, pichhli baar fail hui files baad mein.
        fresh: list[tuple[DriveFile, str, object]] = []
        retries: list[tuple[DriveFile, str, object]] = []
        for f in files:
            name = safe_filename(f.name)
            existing = await self.repo.find_by_drive_id(self.owner_id, f.id)
            same_version = existing is not None and f.md5 and existing.drive_md5 == f.md5
            if same_version and existing.status in ("ready", "no_text"):
                if existing.filename != name:
                    await self.repo.rename(self.owner_id, existing.id, name)
                    result.renamed += 1
                    result.items.append(SyncItem(name, "renamed"))
                else:
                    result.unchanged += 1
                continue
            if f.size is not None and f.size > self.docs.max_upload_bytes:
                mb = self.docs.max_upload_bytes // (1024 * 1024)
                result.skipped += 1
                result.items.append(SyncItem(name, "skipped", f"{mb} MB se badi hai"))
                continue
            (retries if same_version else fresh).append((f, name, existing))

        todo = fresh + retries
        for f, name, existing in todo[: self.max_files_per_run]:
            await self._process(f, name, existing, result)
        result.remaining = max(0, len(todo) - self.max_files_per_run)
        return result

    async def _process(self, f: DriveFile, name: str, existing, result: SyncResult) -> None:
        try:
            data = await self.drive.download(f.id, self.docs.max_upload_bytes)
        except DriveError as exc:
            result.failed += 1
            result.items.append(SyncItem(name, "failed", str(exc)))
            return
        if not looks_like_pdf(data):
            result.failed += 1
            result.items.append(SyncItem(name, "failed", "File PDF nahi lagti"))
            return

        sha = hashlib.sha256(data).hexdigest()
        same = await self.repo.find_by_hash(self.owner_id, sha)
        if same and (existing is None or same.id != existing.id):
            # Same content pehle se index mein hai (upload ya doosri Drive file):
            # dobara Gemini kharcha nahi. Ye file tab tak skip hogi.
            result.skipped += 1
            result.items.append(SyncItem(name, "skipped", f"'{same.filename}' jaisi hi file pehle se hai"))
            return

        if existing:
            await self.repo.reset_for_drive(
                self.owner_id, existing.id, filename=name, sha256=sha,
                size_bytes=len(data), drive_md5=f.md5,
            )
            doc_id, action = existing.id, "updated"
        else:
            if await self.repo.count_documents(self.owner_id) >= self.docs.max_documents:
                result.skipped += 1
                result.items.append(
                    SyncItem(name, "skipped", f"{self.docs.max_documents} PDFs ki limit poori")
                )
                return
            doc = await self.repo.create_document(
                self.owner_id, name, sha, len(data),
                source="drive", drive_file_id=f.id, drive_md5=f.md5,
            )
            doc_id, action = doc.id, "added"

        await self.docs.index_bytes(doc_id, data)  # store_at nahi: file Drive mein hi
        done = await self.repo.get_document(self.owner_id, doc_id)
        if done and done.status == "failed":
            result.failed += 1
            result.items.append(SyncItem(name, "failed", done.error))
        else:
            if action == "added":
                result.added += 1
            else:
                result.updated += 1
            note = "text nahi mila (scan wali PDF?)" if done and done.status == "no_text" else None
            result.items.append(SyncItem(name, action, note))
