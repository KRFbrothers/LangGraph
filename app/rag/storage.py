"""Supabase Storage mein PDF file rakhna aur hatana.

Cloud Run ka disk temporary hai, isliye asli file Supabase Storage ke
PRIVATE bucket mein jaati hai. Bucket na ho to app khud bana leta hai.

Secret key sirf `apikey` header mein jaati hai. Nayi `sb_secret_...` key
JWT nahi hoti; Supabase ka gateway khud andar ka token bana leta hai.
Purani `service_role` key (eyJ...) ke saath Authorization header bhi bhejte hain.
"""

from __future__ import annotations

from typing import Protocol

import httpx


class StorageError(Exception):
    pass


# Network toota (timeout, connection band): saaf Hinglish error, 500 crash nahi.
NETWORK_ERROR = "Supabase Storage tak pahunch nahi paaye. Thodi der baad try karo."


class FileStorage(Protocol):
    async def ensure_bucket(self) -> None: ...

    async def upload(self, path: str, data: bytes, content_type: str) -> None: ...

    async def delete(self, path: str) -> None: ...


class SupabaseStorage:
    def __init__(self, base_url: str, secret_key: str, bucket: str, client: httpx.AsyncClient):
        self._base = base_url.rstrip("/") + "/storage/v1"
        self._bucket = bucket
        self._client = client
        headers = {"apikey": secret_key}
        if secret_key.startswith("eyJ"):  # purani service_role JWT key
            headers["Authorization"] = f"Bearer {secret_key}"
        self._headers = headers

    async def ensure_bucket(self) -> None:
        try:
            r = await self._client.get(f"{self._base}/bucket/{self._bucket}", headers=self._headers)
        except httpx.HTTPError as exc:
            raise StorageError(NETWORK_ERROR) from exc
        if r.status_code == 200:
            if r.json().get("public"):
                raise StorageError(
                    f"Bucket '{self._bucket}' public hai. Supabase mein use private karo."
                )
            return
        try:
            r = await self._client.post(
                f"{self._base}/bucket",
                headers=self._headers,
                json={"id": self._bucket, "name": self._bucket, "public": False},
            )
        except httpx.HTTPError as exc:
            raise StorageError(NETWORK_ERROR) from exc
        if r.status_code not in (200, 201) and "already exists" not in r.text.lower():
            raise StorageError(f"Bucket nahi bana ({r.status_code}). Secret key check karo.")

    async def upload(self, path: str, data: bytes, content_type: str) -> None:
        try:
            r = await self._client.post(
                f"{self._base}/object/{self._bucket}/{path}",
                headers={**self._headers, "Content-Type": content_type, "x-upsert": "true"},
                content=data,
            )
        except httpx.HTTPError as exc:
            raise StorageError(NETWORK_ERROR) from exc
        if r.status_code not in (200, 201):
            raise StorageError(f"File Storage mein save nahi hui ({r.status_code}).")

    async def delete(self, path: str) -> None:
        try:
            r = await self._client.request(
                "DELETE",
                f"{self._base}/object/{self._bucket}",
                headers=self._headers,
                json={"prefixes": [path]},
            )
        except httpx.HTTPError as exc:
            # DocService.delete() ise pakad kar DB row phir bhi hata deta hai.
            raise StorageError(NETWORK_ERROR) from exc
        if r.status_code not in (200, 204, 404):
            raise StorageError(f"File Storage se nahi hati ({r.status_code}).")
