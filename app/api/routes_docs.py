"""PDF ke endpoints (Phase 2).

POST   /v1/docs/upload   -> PDF bhejo (form-data, field ka naam "file")
GET    /v1/docs/status   -> PDF feature on hai ya nahi (aur kyun nahi)
GET    /v1/docs          -> saari PDFs aur unka status
DELETE /v1/docs/{id}     -> PDF hatao (file + tukde dono)
POST   /v1/docs/search   -> seedha search (chat ke bina test karne ke liye)

Google Drive folder:
GET    /v1/docs/drive/status -> folder dikh raha hai? kis email ke saath share karna hai?
POST   /v1/docs/drive/sync   -> folder ki nayi/badli PDFs index karo, hati hui ka index hatao
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status

from app.api.deps import get_docs, get_drive_sync, require_owner
from app.api.schemas import (
    DocsStatus,
    DocumentList,
    DocumentOut,
    DriveStatus,
    DriveSyncItemOut,
    DriveSyncResponse,
    SearchHitOut,
    SearchRequest,
    SearchResponse,
    UploadResponse,
)
from app.drive.client import DriveError, drive_view_link
from app.drive.sync import DriveSync, SyncBusy
from app.rag.embed import EmbedError
from app.rag.repo import DocumentRecord
from app.rag.service import DocService, DriveManaged, UploadRejected

router = APIRouter(prefix="/v1/docs", tags=["docs"])


def _out(d: DocumentRecord) -> DocumentOut:
    return DocumentOut(
        id=d.id,
        filename=d.filename,
        status=d.status,
        error=d.error,
        page_count=d.page_count,
        chunk_count=d.chunk_count,
        size_bytes=d.size_bytes,
        source=d.source,
        drive_link=drive_view_link(d.drive_file_id) if d.drive_file_id else None,
    )


@router.get("/status", response_model=DocsStatus)
async def docs_status(request: Request, _: str = Depends(require_owner)) -> DocsStatus:
    enabled = getattr(request.app.state, "docs", None) is not None
    reason = None if enabled else getattr(request.app.state, "docs_disabled_reason", None)
    return DocsStatus(enabled=enabled, reason=reason)


@router.post("/upload", response_model=UploadResponse)
async def upload(
    file: UploadFile = File(...),
    _: str = Depends(require_owner),
    docs: DocService = Depends(get_docs),
) -> UploadResponse:
    # Limit se 1 byte zyada padho: itna mila to file badi hai, poori memory mein mat lo.
    data = await file.read(docs.max_upload_bytes + 1)
    try:
        result = await docs.upload(file.filename, data)
    except UploadRejected as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    return UploadResponse(document=_out(result.document), duplicate=result.duplicate)


@router.get("", response_model=DocumentList)
async def list_docs(
    _: str = Depends(require_owner), docs: DocService = Depends(get_docs)
) -> DocumentList:
    return DocumentList(documents=[_out(d) for d in await docs.list()])


@router.get("/drive/status", response_model=DriveStatus)
async def drive_status(request: Request, _: str = Depends(require_owner)) -> DriveStatus:
    sync: DriveSync | None = getattr(request.app.state, "drive_sync", None)
    if sync is None:
        reason = getattr(request.app.state, "drive_disabled_reason", None)
        return DriveStatus(enabled=False, reason=reason)
    return DriveStatus(enabled=True, **(await sync.status()))


@router.post("/drive/sync", response_model=DriveSyncResponse)
async def drive_sync(
    _: str = Depends(require_owner), sync: DriveSync = Depends(get_drive_sync)
) -> DriveSyncResponse:
    try:
        r = await sync.sync()
    except SyncBusy as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except DriveError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    return DriveSyncResponse(
        folder_name=r.folder_name, total_in_folder=r.total_in_folder, added=r.added,
        updated=r.updated, renamed=r.renamed, unchanged=r.unchanged, removed=r.removed,
        failed=r.failed, skipped=r.skipped, remaining=r.remaining,
        items=[DriveSyncItemOut(name=i.name, action=i.action, note=i.note) for i in r.items],
    )


@router.delete("/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_doc(
    doc_id: str, _: str = Depends(require_owner), docs: DocService = Depends(get_docs)
) -> None:
    try:
        deleted = await docs.delete(doc_id)
    except DriveManaged as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    if not deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Ye PDF nahi mili.")


@router.post("/search", response_model=SearchResponse)
async def search(
    body: SearchRequest, _: str = Depends(require_owner), docs: DocService = Depends(get_docs)
) -> SearchResponse:
    try:
        hits = await docs.search(body.query, body.k)
    except EmbedError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    return SearchResponse(
        hits=[
            SearchHitOut(
                document_id=h.document_id, filename=h.filename, page=h.page,
                text=h.text, score=round(h.score, 4),
            )
            for h in hits
        ]
    )
