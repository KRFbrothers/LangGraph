"""Google Drive folder sync ke tests (FakeDrive, internet nahi)."""

import pytest
from fastapi.testclient import TestClient

from app.drive.sync import DriveSync, SyncBusy
from app.main import create_app
from app.rag.service import DocService
from tests.fakes import FakeDrive, FakeEmbedder, MemoryDocRepo, MemoryStorage, make_pdf

KEY = {"X-API-Key": "test-key"}


def setup(max_files=5, **kw):
    storage = MemoryStorage()
    embedder = FakeEmbedder()
    docs = DocService(MemoryDocRepo(), storage, embedder, max_upload_bytes=200_000, **kw)
    drive = FakeDrive()
    return DriveSync(drive, docs, "FOLDER123456", max_files_per_run=max_files), drive, docs, storage, embedder


async def test_new_pdfs_are_indexed_without_storage_copy():
    sync, drive, docs, storage, _ = setup()
    drive.put("f1", "report.pdf", make_pdf(["Intro", "Total budget 5 lakh hai"]))
    drive.put("f2", "notes.pdf", make_pdf(["Team meeting Monday ko"]))

    r = await sync.sync()
    assert (r.added, r.remaining, r.failed) == (2, 0, 0)
    assert storage.files == {}  # file Drive mein hi, Supabase Storage mein copy nahi

    listed = {d.filename: d for d in await docs.list()}
    assert listed["report.pdf"].source == "drive" and listed["report.pdf"].status == "ready"
    assert listed["report.pdf"].storage_path == "drive:f1"
    hits = await docs.search("budget")
    assert hits[0].filename == "report.pdf" and hits[0].page == 2


async def test_second_sync_does_nothing_when_unchanged():
    sync, drive, _, _, embedder = setup()
    drive.put("f1", "report.pdf", make_pdf(["budget 5 lakh"]))
    await sync.sync()
    calls, downloads = embedder.calls, list(drive.downloads)

    r = await sync.sync()
    assert (r.added, r.updated, r.unchanged) == (0, 0, 1)
    assert embedder.calls == calls and drive.downloads == downloads  # koi kharcha nahi


async def test_changed_file_is_reindexed_and_rename_is_cheap():
    sync, drive, docs, _, embedder = setup()
    drive.put("f1", "report.pdf", make_pdf(["budget 5 lakh"]))
    await sync.sync()

    drive.put("f1", "report.pdf", make_pdf(["budget ab 9 lakh"]))
    r = await sync.sync()
    assert r.updated == 1
    hits = await docs.search("budget")
    assert "9 lakh" in hits[0].text and len(await docs.list()) == 1

    calls = embedder.calls
    drive.put("f1", "report-final.pdf", drive.files["f1"][1])  # sirf naam badla
    r = await sync.sync()
    assert r.renamed == 1 and embedder.calls == calls
    assert (await docs.list())[0].filename == "report-final.pdf"


async def test_removed_from_folder_removes_index_only():
    sync, drive, docs, _, _ = setup()
    drive.put("f1", "report.pdf", make_pdf(["budget 5 lakh"]))
    await sync.sync()
    del drive.files["f1"]

    r = await sync.sync()
    assert r.removed == 1 and await docs.list() == []
    assert await docs.search("budget") == []


async def test_uploads_are_never_removed_by_sync():
    sync, drive, docs, storage, _ = setup()
    up = await docs.upload("upload.pdf", make_pdf(["purani upload wali file"]))
    r = await sync.sync()  # folder khaali
    assert r.removed == 0
    assert [d.id for d in await docs.list()] == [up.document.id]
    assert len(storage.files) == 1


async def test_same_content_as_upload_is_skipped_not_duplicated():
    sync, drive, docs, _, embedder = setup()
    data = make_pdf(["same content"])
    await docs.upload("upload.pdf", data)
    calls = embedder.calls
    drive.put("f1", "copy.pdf", data)

    r = await sync.sync()
    assert r.skipped == 1 and r.added == 0 and embedder.calls == calls
    assert "upload.pdf" in r.items[0].note
    assert len(await docs.list()) == 1


async def test_per_run_limit_and_remaining():
    sync, drive, docs, _, _ = setup(max_files=2)
    for i in range(5):
        drive.put(f"f{i}", f"doc{i}.pdf", make_pdf([f"page number {i}"]))
    r1 = await sync.sync()
    assert (r1.added, r1.remaining) == (2, 3)
    r2 = await sync.sync()
    r3 = await sync.sync()
    assert (r2.added, r3.added, r3.remaining) == (2, 1, 0)
    assert len(await docs.list()) == 5


async def test_too_big_and_not_pdf_and_embed_fail():
    sync, drive, docs, _, embedder = setup()
    drive.put("big", "big.pdf", b"%PDF-1.4\n" + b"0" * 300_000)
    drive.put("bad", "bad.pdf", b"hello, PDF nahi")
    r = await sync.sync()
    assert r.skipped == 1 and r.failed == 1 and await docs.list() == []

    del drive.files["big"], drive.files["bad"]
    embedder.fail = True
    drive.put("f1", "report.pdf", make_pdf(["budget"]))
    r = await sync.sync()
    assert r.failed == 1 and "limit" in r.items[0].note
    # agli baar (limit wapas) wahi file dobara try hoti hai
    embedder.fail = False
    r = await sync.sync()
    assert r.updated == 1 and (await docs.list())[0].status == "ready"


async def test_failed_retries_go_after_new_files():
    sync, drive, _, _, embedder = setup(max_files=1)
    embedder.fail = True
    drive.put("a", "a.pdf", make_pdf(["aaa"]))
    await sync.sync()  # a fail
    embedder.fail = False
    drive.put("b", "b.pdf", make_pdf(["bbb"]))
    r = await sync.sync()
    assert [i.name for i in r.items] == ["b.pdf"] and r.remaining == 1


async def test_upload_of_drive_file_is_duplicate():
    sync, drive, docs, storage, _ = setup()
    data = make_pdf(["drive wali"])
    drive.put("f1", "d.pdf", data)
    await sync.sync()
    res = await docs.upload("same.pdf", data)
    assert res.duplicate and res.document.source == "drive" and storage.files == {}


async def test_busy_lock():
    sync, drive, _, _, _ = setup()
    async with sync._lock:
        with pytest.raises(SyncBusy):
            await sync.sync()


async def test_status_shows_email_and_error():
    sync, drive, _, _, _ = setup()
    drive.put("f1", "a.pdf", make_pdf(["x"]))
    st = await sync.status()
    assert st["ok"] and st["folder_name"] == "Agent PDFs" and st["pdfs_in_folder"] == 1
    drive.error = "Drive folder nahi mila, ya robot email ke saath share nahi hai."
    st = await sync.status()
    assert not st["ok"] and "robot@proj.iam.gserviceaccount.com" in st["reason"]


# ---------- API ----------
@pytest.fixture
def api(settings, make_graph):
    sync, drive, docs, _, _ = setup()
    graph, _ = make_graph("ok")
    with TestClient(create_app(settings=settings, graph=graph, docs=docs, drive_sync=sync)) as c:
        yield c, drive


def test_drive_endpoints(api):
    c, drive = api
    assert c.post("/v1/docs/drive/sync").status_code == 401
    drive.put("f1", "report.pdf", make_pdf(["budget 5 lakh"]))

    st = c.get("/v1/docs/drive/status", headers=KEY).json()
    assert st["enabled"] and st["ok"] and st["service_account"].startswith("robot@")

    r = c.post("/v1/docs/drive/sync", headers=KEY)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["added"] == 1 and body["items"][0]["action"] == "added"

    doc = c.get("/v1/docs", headers=KEY).json()["documents"][0]
    assert doc["source"] == "drive"
    assert doc["drive_link"] == "https://drive.google.com/file/d/f1/view"

    r = c.delete(f"/v1/docs/{doc['id']}", headers=KEY)
    assert r.status_code == 400 and "Drive" in r.json()["detail"]

    drive.error = "Google Drive API on nahi hai."
    r = c.post("/v1/docs/drive/sync", headers=KEY)
    assert r.status_code == 502 and "API" in r.json()["detail"]


def test_drive_off_by_default(settings, make_graph, ):
    graph, _ = make_graph("ok")
    docs = DocService(MemoryDocRepo(), MemoryStorage(), FakeEmbedder())
    with TestClient(create_app(settings=settings, graph=graph, docs=docs)) as c:
        st = c.get("/v1/docs/drive/status", headers=KEY).json()
        assert st["enabled"] is False and "DRIVE_FOLDER_ID" in st["reason"]
        r = c.post("/v1/docs/drive/sync", headers=KEY)
        assert r.status_code == 503 and "DRIVE_FOLDER_ID" in r.json()["detail"]
        # upload pehle jaisa chalta hai
        up = c.post("/v1/docs/upload", headers=KEY,
                    files={"file": ("a.pdf", make_pdf(["x"]), "application/pdf")})
        assert up.status_code == 200 and up.json()["document"]["source"] == "upload"
