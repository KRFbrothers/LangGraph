"""GoogleDrive client ke tests: nakli HTTP (httpx.MockTransport) aur nakli token."""

import httpx
import pytest

from app.drive.client import DriveError, GoogleDrive, parse_folder_id
from app.main import _setup_drive


class FakeCreds:
    def __init__(self):
        self.token = None
        self.refreshes = 0
        self.service_account_email = "default"

    @property
    def valid(self):
        return self.token is not None

    def refresh(self, request):
        self.refreshes += 1
        self.token = f"tok{self.refreshes}"
        self.service_account_email = "123-compute@developer.gserviceaccount.com"


def make_client(handler):
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    creds = FakeCreds()
    return GoogleDrive(http, credentials=creds), creds, http


def test_parse_folder_id():
    fid = "1AbCdEfGhIjKlMnOpQrSt"
    assert parse_folder_id(fid) == fid
    assert parse_folder_id(f"https://drive.google.com/drive/folders/{fid}?usp=sharing") == fid
    assert parse_folder_id(f"https://drive.google.com/drive/u/0/folders/{fid}") == fid
    assert parse_folder_id(f"https://drive.google.com/open?id={fid}") == fid
    assert parse_folder_id("  ") == ""
    with pytest.raises(ValueError):
        parse_folder_id("mera folder")


async def test_list_pdfs_pages_and_query():
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        assert req.headers["authorization"].startswith("Bearer tok")
        if req.url.params.get("pageToken") == "p2":
            return httpx.Response(200, json={"files": [
                {"id": "b", "name": "b.pdf", "modifiedTime": "2026-12-12T10:00:00Z"}]})
        return httpx.Response(200, json={"nextPageToken": "p2", "files": [
            {"id": "a", "name": "a.pdf", "md5Checksum": "m1", "size": "123"}]})

    drive, creds, http = make_client(handler)
    files = await drive.list_pdfs("FOLDER123456")
    await http.aclose()
    assert [f.id for f in files] == ["a", "b"]
    assert files[0].md5 == "m1" and files[0].size == 123
    assert files[1].md5 == "mtime:2026-12-12T10:00:00Z" and files[1].size is None
    q = seen[0].url.params["q"]
    assert "'FOLDER123456' in parents" in q and "application/pdf" in q and "trashed = false" in q
    assert creds.refreshes == 1  # token ek hi baar liya


async def test_folder_errors_are_friendly():
    def handler(req):
        if "notshared" in req.url.path:
            return httpx.Response(404, json={"error": {"message": "File not found"}})
        if "apioff" in req.url.path:
            return httpx.Response(403, text="Google Drive API has not been used in project 1 before or it is disabled")
        if "afile" in req.url.path:
            return httpx.Response(200, json={"id": "afile", "name": "x.pdf", "mimeType": "application/pdf"})
        return httpx.Response(200, json={"id": "ok", "name": "Agent PDFs",
                                         "mimeType": "application/vnd.google-apps.folder"})

    drive, _, http = make_client(handler)
    assert (await drive.folder("okfolder")).name == "Agent PDFs"
    with pytest.raises(DriveError, match="share"):
        await drive.folder("notshared")
    with pytest.raises(DriveError, match="Drive API on nahi"):
        await drive.folder("apioff")
    with pytest.raises(DriveError, match="folder ka nahi"):
        await drive.folder("afile")
    assert await drive.account_email() == "123-compute@developer.gserviceaccount.com"
    await http.aclose()


async def test_retry_once_on_401():
    calls = []

    def handler(req):
        calls.append(req.headers["authorization"])
        if len(calls) == 1:
            return httpx.Response(401)
        return httpx.Response(200, json={"files": []})

    drive, creds, http = make_client(handler)
    assert await drive.list_pdfs("FOLDER123456") == []
    await http.aclose()
    assert calls == ["Bearer tok1", "Bearer tok2"] and creds.refreshes == 2


async def test_download_stops_when_too_big():
    def handler(req):
        assert req.url.params["alt"] == "media"
        return httpx.Response(200, content=b"x" * 5000)

    drive, _, http = make_client(handler)
    assert len(await drive.download("f", 10_000)) == 5000
    with pytest.raises(DriveError, match="MB se badi"):
        await drive.download("f", 1000)
    await http.aclose()


async def test_download_retries_once_on_401():
    """Download ke beech token expire (401): ek baar naya token lekar file mil jaaye."""
    calls = []

    def handler(req):
        calls.append(req.headers["authorization"])
        if len(calls) == 1:
            return httpx.Response(401, text="expired")
        return httpx.Response(200, content=b"%PDF-1.4 data")

    drive, creds, http = make_client(handler)
    assert await drive.download("f", 10_000) == b"%PDF-1.4 data"
    await http.aclose()
    assert calls == ["Bearer tok1", "Bearer tok2"] and creds.refreshes == 2


async def test_download_second_401_is_drive_error():
    def handler(req):
        return httpx.Response(401, text="expired")

    drive, creds, http = make_client(handler)
    with pytest.raises(DriveError, match="401"):
        await drive.download("f", 10_000)
    await http.aclose()
    assert creds.refreshes == 2  # sirf ek baar dobara, loop nahi


class _BrokenStream(httpx.AsyncByteStream):
    """Thoda data bhejo, phir connection tod do (beech stream mein network error)."""

    async def __aiter__(self):
        yield b"%PDF-1.4 aadha"
        raise httpx.ReadError("connection toota")


async def test_download_network_error_mid_stream_is_drive_error():
    def handler(req):
        return httpx.Response(200, stream=_BrokenStream())

    drive, _, http = make_client(handler)
    with pytest.raises(DriveError, match="pahunch nahi paaye"):
        await drive.download("f", 10_000)
    await http.aclose()


async def test_network_error_on_api_call_is_drive_error():
    def handler(req):
        raise httpx.ConnectTimeout("slow")

    drive, _, http = make_client(handler)
    with pytest.raises(DriveError, match="pahunch nahi paaye"):
        await drive.list_pdfs("FOLDER123456")
    with pytest.raises(DriveError, match="pahunch nahi paaye"):
        await drive.download("f", 10_000)
    await http.aclose()


def test_setup_drive_reasons(settings):
    assert "PDF feature band" in _setup_drive(settings, None, None)[1]
    assert "DRIVE_FOLDER_ID" in _setup_drive(settings, object(), None)[1]
    bad = settings.model_copy(update={"drive_folder_id": "mera folder"})
    assert "samajh nahi aaya" in _setup_drive(bad, object(), None)[1]
    good = settings.model_copy(update={"drive_folder_id": "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOp"})
    sync, reason = _setup_drive(good, object(), None)
    assert reason is None and sync.folder_id == "1AbCdEfGhIjKlMnOp"


def test_cloud_run_credentials_get_drive_scope(monkeypatch):
    """Cloud Run (metadata server) wale credentials par drive.readonly scope lagta hai."""
    import google.auth
    from google.auth import compute_engine

    from app.drive.client import DRIVE_SCOPES

    monkeypatch.setattr(google.auth, "default", lambda scopes=None: (compute_engine.Credentials(), "p"))
    creds = GoogleDrive(None)._load_credentials()
    assert isinstance(creds, compute_engine.Credentials)
    assert list(creds.scopes) == DRIVE_SCOPES
