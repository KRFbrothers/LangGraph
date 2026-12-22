"""Google Drive se folder ki PDFs ki list lena aur file download karna.

Login kaise hota hai (koi password ya key file nahi):
Cloud Run service ki apni ek Google pehchaan hoti hai, jise "service account"
kehte hain (ek robot Google account, email jaisa: ...@developer.gserviceaccount.com).
Tum Drive mein apna folder us email ke saath "Viewer" share karte ho. Bas.
App Cloud Run ke andar se hi us robot account ka token le leta hai
(google.auth.default), isliye koi secret Cloud Run mein daalna nahi padta.

Sirf padhne ki permission maangte hain (drive.readonly). App Drive mein
kuch likhta, badalta ya delete nahi karta.

Local computer par chalana ho to `gcloud auth application-default login`
ya GOOGLE_APPLICATION_CREDENTIALS wali file se bhi yahi code chalta hai.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Protocol

import httpx

DRIVE_SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
API = "https://www.googleapis.com/drive/v3"
FOLDER_MIME = "application/vnd.google-apps.folder"
PDF_MIME = "application/pdf"

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,}$")
_URL_ID_RE = re.compile(r"/folders/([A-Za-z0-9_-]{10,})|[?&]id=([A-Za-z0-9_-]{10,})")


class DriveError(Exception):
    """User ko dikhane layak wajah, Hinglish mein."""


# Network toota (timeout, connection band): ek file ka error poori sync na giraye.
NETWORK_ERROR = "Google Drive tak pahunch nahi paaye. Thodi der baad try karo."


@dataclass
class DriveFile:
    id: str
    name: str
    md5: str | None
    size: int | None
    modified_time: str | None


@dataclass
class DriveFolder:
    id: str
    name: str


class DriveApi(Protocol):
    async def account_email(self) -> str | None: ...
    async def folder(self, folder_id: str) -> DriveFolder: ...
    async def list_pdfs(self, folder_id: str) -> list[DriveFile]: ...
    async def download(self, file_id: str, max_bytes: int) -> bytes: ...


def parse_folder_id(value: str) -> str:
    """Folder ka ID, ya poora Drive link: dono chalenge.

    https://drive.google.com/drive/folders/1AbC...?usp=sharing -> 1AbC...
    """
    value = (value or "").strip()
    if not value:
        return ""
    m = _URL_ID_RE.search(value)
    if m:
        return m.group(1) or m.group(2)
    if _ID_RE.match(value):
        return value
    raise ValueError("DRIVE_FOLDER_ID samajh nahi aaya. Folder ka link ya ID daalo.")


def _q_literal(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


class GoogleDrive:
    """Drive REST API v3, httpx se. Token google-auth deta hai."""

    def __init__(self, http: httpx.AsyncClient, credentials=None):
        self._http = http
        self._creds = credentials
        self._lock = asyncio.Lock()

    # ---------- token ----------
    def _load_credentials(self):
        import google.auth
        from google.auth import credentials as ga_credentials
        from google.auth.exceptions import DefaultCredentialsError

        try:
            creds, _ = google.auth.default(scopes=DRIVE_SCOPES)
        except DefaultCredentialsError as exc:
            raise DriveError(
                "Google login nahi mila. Ye Cloud Run par apne aap milta hai; local par "
                "`gcloud auth application-default login` chalao."
            ) from exc
        # Cloud Run wale (metadata) credentials par scope khud lagana padta hai.
        if isinstance(creds, ga_credentials.Scoped):
            creds = creds.with_scopes(DRIVE_SCOPES)
        return creds

    def _refresh_sync(self, force: bool = False) -> None:
        from google.auth.exceptions import RefreshError, TransportError
        from google.auth.transport.requests import Request

        if self._creds is None:
            self._creds = self._load_credentials()
        if force or not self._creds.valid:
            try:
                self._creds.refresh(Request())
            except (RefreshError, TransportError) as exc:
                raise DriveError("Google se token nahi mila (Cloud Run logs dekho).") from exc

    async def _token(self, force: bool = False) -> str:
        async with self._lock:
            if force or self._creds is None or not self._creds.valid:
                await asyncio.to_thread(self._refresh_sync, force)
            return self._creds.token

    async def account_email(self) -> str | None:
        """Kis robot email ke saath folder share karna hai. Na pata chale to None."""
        try:
            await self._token()
        except DriveError:
            return None
        email = getattr(self._creds, "service_account_email", None)
        return email if email and email != "default" else None

    # ---------- API calls ----------
    async def _get(self, path: str, params: dict) -> httpx.Response:
        token = await self._token()
        try:
            r = await self._http.get(
                f"{API}/{path}", params=params, headers={"Authorization": f"Bearer {token}"}
            )
            if r.status_code == 401:  # token beech mein expire: ek baar naya lo
                token = await self._token(force=True)
                r = await self._http.get(
                    f"{API}/{path}", params=params, headers={"Authorization": f"Bearer {token}"}
                )
        except httpx.HTTPError as exc:
            raise DriveError(NETWORK_ERROR) from exc
        return r

    @staticmethod
    def _api_error(r: httpx.Response, what: str) -> DriveError:
        text = r.text.lower()
        if r.status_code == 403 and (
            "has not been used" in text or "is disabled" in text or "service_disabled" in text
        ):
            return DriveError(
                "Google Drive API on nahi hai. Google Cloud > APIs & Services > Library > "
                "'Google Drive API' > Enable karo."
            )
        if r.status_code == 429 or (r.status_code == 403 and "rate" in text):
            return DriveError("Google Drive abhi bahut requests bol raha hai. Thodi der baad try karo.")
        if r.status_code == 404:
            return DriveError(f"{what} nahi mila, ya robot email ke saath share nahi hai.")
        return DriveError(f"Google Drive error ({r.status_code}) {what} par.")

    async def folder(self, folder_id: str) -> DriveFolder:
        r = await self._get(
            f"files/{folder_id}",
            {"fields": "id,name,mimeType,trashed", "supportsAllDrives": "true"},
        )
        if r.status_code != 200:
            raise self._api_error(r, "Drive folder")
        body = r.json()
        if body.get("mimeType") != FOLDER_MIME:
            raise DriveError("DRIVE_FOLDER_ID folder ka nahi, kisi file ka hai.")
        if body.get("trashed"):
            raise DriveError("Ye Drive folder Trash mein hai.")
        return DriveFolder(id=body["id"], name=body.get("name", ""))

    async def list_pdfs(self, folder_id: str) -> list[DriveFile]:
        """Sirf isi folder ki PDFs (andar ke sub-folders nahi), Trash wali nahi."""
        q = f"'{_q_literal(folder_id)}' in parents and mimeType = '{PDF_MIME}' and trashed = false"
        files: list[DriveFile] = []
        page_token = None
        for _ in range(50):  # 50 x 100 = 5000 files tak; usse zyada ki zaroorat nahi
            params = {
                "q": q,
                "fields": "nextPageToken,files(id,name,md5Checksum,size,modifiedTime)",
                "pageSize": "100",
                "orderBy": "name",
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            }
            if page_token:
                params["pageToken"] = page_token
            r = await self._get("files", params)
            if r.status_code != 200:
                raise self._api_error(r, "Drive folder ki list")
            body = r.json()
            for f in body.get("files", []):
                size = f.get("size")
                files.append(
                    DriveFile(
                        id=f["id"],
                        name=f.get("name") or "document.pdf",
                        # md5 na mile (kabhi kabhi) to modifiedTime se badlav pakdo
                        md5=f.get("md5Checksum")
                        or (f"mtime:{f['modifiedTime']}" if f.get("modifiedTime") else None),
                        size=int(size) if size is not None else None,
                        modified_time=f.get("modifiedTime"),
                    )
                )
            page_token = body.get("nextPageToken")
            if not page_token:
                return files
        raise DriveError("Drive folder mein bahut zyada files hain (5000 se zyada).")

    async def download(self, file_id: str, max_bytes: int) -> bytes:
        """Poori file memory mein. max_bytes se badi ho to beech mein rok do."""
        token = await self._token()
        try:
            data = await self._download_once(file_id, max_bytes, token, retry_on_401=True)
            if data is None:  # 401: token beech mein expire, ek baar naya lekar dobara
                token = await self._token(force=True)
                data = await self._download_once(file_id, max_bytes, token, retry_on_401=False)
        except httpx.HTTPError as exc:  # timeout ya beech stream mein connection toota
            raise DriveError(NETWORK_ERROR) from exc
        return data

    async def _download_once(
        self, file_id: str, max_bytes: int, token: str, *, retry_on_401: bool
    ) -> bytes | None:
        """Ek koshish. Pehli baar 401 aaye to None (upar wala naya token lekar dobara bulata hai)."""
        url = f"{API}/files/{file_id}"
        params = {"alt": "media", "supportsAllDrives": "true"}
        async with self._http.stream(
            "GET", url, params=params, headers={"Authorization": f"Bearer {token}"}
        ) as r:
            if r.status_code == 401 and retry_on_401:
                await r.aread()
                return None
            if r.status_code != 200:
                await r.aread()
                raise self._api_error(r, "Drive file")
            buf = bytearray()
            async for part in r.aiter_bytes():
                buf.extend(part)
                if len(buf) > max_bytes:
                    raise DriveError(f"File {max_bytes // (1024 * 1024)} MB se badi hai.")
            return bytes(buf)


def drive_view_link(file_id: str) -> str:
    return f"https://drive.google.com/file/d/{file_id}/view"
