import pytest

from app.rag.chunk import chunk_pages
from app.rag.extract import NotAPdf, Page, extract_pages
from app.rag.service import DocService, UploadRejected, safe_filename
from tests.fakes import FakeEmbedder, MemoryDocRepo, MemoryStorage, make_pdf


def make_service(**kw):
    embedder = kw.pop("embedder", FakeEmbedder())
    return DocService(MemoryDocRepo(), MemoryStorage(), embedder, **kw)


# ---------- extract ----------
def test_extract_pages_keeps_page_numbers():
    pages = extract_pages(make_pdf(["Pehla page budget", "Doosra page team"]))
    assert [p.number for p in pages] == [1, 2]
    assert "budget" in pages[0].text and "team" in pages[1].text


def test_extract_rejects_non_pdf():
    with pytest.raises(NotAPdf):
        extract_pages(b"hello, main PDF nahi hoon")


# ---------- chunk ----------
def test_chunks_never_cross_pages_and_overlap():
    long = " ".join(f"shabd{i}" for i in range(400))  # ~3000 chars
    chunks = chunk_pages([Page(1, long), Page(2, "chhota page")], size=1000, overlap=100)
    assert {c.page for c in chunks} == {1, 2}
    page1 = [c for c in chunks if c.page == 1]
    assert len(page1) >= 3
    assert all(len(c.text) <= 1000 for c in chunks)
    # overlap: agla tukda pichhle ke aakhri hisse se shuru hota hai
    assert page1[0].text.split()[-1] in page1[1].text
    assert [c.index for c in chunks] == list(range(len(chunks)))


def test_chunk_skips_empty_pages_and_strips_nul():
    chunks = chunk_pages([Page(1, "  \n "), Page(2, "a\x00b")])
    assert len(chunks) == 1 and chunks[0].page == 2 and "\x00" not in chunks[0].text


def test_safe_filename():
    assert safe_filename("../../etc/report.pdf") == "report.pdf"
    assert safe_filename(None) == "document.pdf"


# ---------- service ----------
async def test_upload_then_search_returns_source_and_page():
    svc = make_service()
    pdf = make_pdf(["Intro aur team ke baare mein", "Total budget 5 lakh rupaye hai"])
    res = await svc.upload("report.pdf", pdf)
    assert res.document.status == "ready" and res.document.page_count == 2
    assert res.document.chunk_count == 2
    assert svc.storage.files[res.document.storage_path] == pdf

    hits = await svc.search("budget kitna hai")
    assert hits[0].filename == "report.pdf" and hits[0].page == 2

    text = await svc.search_as_text("budget kitna hai")
    assert "report.pdf, page 2" in text and "5 lakh" in text


async def test_duplicate_upload_is_skipped():
    svc = make_service()
    pdf = make_pdf(["kuch text"])
    first = await svc.upload("a.pdf", pdf)
    calls = svc.embedder.calls
    second = await svc.upload("a-copy.pdf", pdf)
    assert second.duplicate and second.document.id == first.document.id
    assert svc.embedder.calls == calls  # dobara embed nahi hua


async def test_scanned_pdf_gets_no_text_status():
    svc = make_service()
    res = await svc.upload("scan.pdf", make_pdf([""]))
    assert res.document.status == "no_text" and "text nahi mila" in res.document.error


async def test_embed_failure_marks_failed_and_retry_works():
    embedder = FakeEmbedder(fail=True)
    svc = make_service(embedder=embedder)
    pdf = make_pdf(["budget page"])
    res = await svc.upload("r.pdf", pdf)
    assert res.document.status == "failed" and "limit" in res.document.error

    embedder.fail = False
    again = await svc.upload("r.pdf", pdf)
    assert not again.duplicate and again.document.status == "ready"
    assert again.document.id == res.document.id


@pytest.mark.parametrize(
    "data,msg",
    [(b"", "khaali"), (b"not a pdf", "Sirf PDF"), (b"%PDF-" + b"x" * 2000, "badi")],
)
async def test_upload_rejections(data, msg):
    svc = make_service(max_upload_bytes=1000)
    with pytest.raises(UploadRejected, match=msg):
        await svc.upload("x.pdf", data)


async def test_broken_pdf_marked_failed():
    svc = make_service()
    res = await svc.upload("broken.pdf", b"%PDF-1.4\n garbage without xref")
    assert res.document.status in ("failed", "no_text")


async def test_max_documents_limit():
    svc = make_service(max_documents=1)
    await svc.upload("a.pdf", make_pdf(["ek"]))
    with pytest.raises(UploadRejected, match="limit"):
        await svc.upload("b.pdf", make_pdf(["do"]))


async def test_delete_removes_file_and_chunks():
    svc = make_service()
    res = await svc.upload("a.pdf", make_pdf(["budget"]))
    assert await svc.delete(res.document.id)
    assert svc.storage.files == {} and await svc.list() == []
    assert await svc.search("budget") == []
    assert not await svc.delete(res.document.id)


async def test_search_as_text_when_nothing_found_or_quota_gone():
    svc = make_service()
    assert "kuch nahi mila" in await svc.search_as_text("kuch bhi")
    svc.embedder.fail = True
    assert "nahi ho paya" in await svc.search_as_text("kuch bhi")


# ---------- Supabase Storage: network error ----------
def _storage(exc: Exception):
    import httpx

    from app.rag.storage import SupabaseStorage

    def handler(req):
        raise exc

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return SupabaseStorage("https://x.supabase.co", "sb_secret_x", "agent-docs", http), http


@pytest.mark.parametrize("kind", ["timeout", "connect"])
async def test_storage_network_error_becomes_storage_error(kind):
    """Timeout ya connection toota: teeno calls saaf StorageError dein, httpx error nahi."""
    import httpx

    from app.rag.storage import StorageError

    exc = httpx.ReadTimeout("slow") if kind == "timeout" else httpx.ConnectError("band")
    storage, http = _storage(exc)
    with pytest.raises(StorageError, match="pahunch nahi paaye") as info:
        await storage.ensure_bucket()
    assert info.value.__cause__ is exc
    with pytest.raises(StorageError, match="pahunch nahi paaye"):
        await storage.upload("a/b.pdf", b"%PDF", "application/pdf")
    with pytest.raises(StorageError, match="pahunch nahi paaye"):
        await storage.delete("a/b.pdf")
    await http.aclose()


async def test_delete_still_removes_row_when_storage_times_out():
    """Storage timeout par bhi delete 500 nahi deta: DB row hat jaati hai."""
    import httpx

    svc = make_service()
    res = await svc.upload("a.pdf", make_pdf(["budget"]))
    svc.storage, http = _storage(httpx.ReadTimeout("slow"))
    assert await svc.delete(res.document.id)
    assert await svc.list() == []
    await http.aclose()
