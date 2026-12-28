"""Local and Supabase-backed document storage."""

import asyncio
import os
import shutil
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

import httpx
from fastapi import HTTPException, UploadFile

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger("document_storage")

CHUNK_SIZE = 1024 * 1024


class DocumentStorage:
    def __init__(self) -> None:
        self.max_file_size = settings.MAX_FILE_SIZE_MB * 1024 * 1024

    def _object_url(self, key: str) -> str:
        base_url = settings.SUPABASE_URL.rstrip("/")
        bucket = quote(settings.SUPABASE_STORAGE_BUCKET, safe="")
        object_key = quote(key, safe="/")
        return f"{base_url}/storage/v1/object/{bucket}/{object_key}"

    def _download_url(self, key: str) -> str:
        base_url = settings.SUPABASE_URL.rstrip("/")
        bucket = quote(settings.SUPABASE_STORAGE_BUCKET, safe="")
        object_key = quote(key, safe="/")
        return f"{base_url}/storage/v1/object/authenticated/{bucket}/{object_key}"

    def _headers(self) -> dict[str, str]:
        token = settings.SUPABASE_SERVICE_ROLE_KEY
        return {"apikey": token, "Authorization": f"Bearer {token}"}

    async def save_upload(self, upload: UploadFile, key: str) -> str:
        """Validate and stage an upload, then persist it to the selected backend."""
        temp_path = ""
        size = 0
        try:
            with tempfile.NamedTemporaryFile(delete=False) as staged:
                temp_path = staged.name
                while True:
                    chunk = await upload.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > self.max_file_size:
                        raise HTTPException(
                            status_code=413,
                            detail=f"File too large. Maximum size is {settings.MAX_FILE_SIZE_MB}MB.",
                        )
                    staged.write(chunk)

            if size == 0:
                raise HTTPException(status_code=400, detail="Uploaded file is empty.")

            if settings.STORAGE_BACKEND == "local":
                destination = os.path.join(settings.UPLOAD_DIR, *key.split("/"))
                os.makedirs(os.path.dirname(destination), exist_ok=True)
                await asyncio.to_thread(shutil.move, temp_path, destination)
                temp_path = ""
                return destination

            headers = self._headers()
            headers.update({
                "Content-Type": upload.content_type or "application/octet-stream",
                "Content-Length": str(size),
                "x-upsert": "true",
            })
            async with httpx.AsyncClient(timeout=httpx.Timeout(120)) as client:
                with open(temp_path, "rb") as staged:
                    async def body():
                        while True:
                            chunk = await asyncio.to_thread(staged.read, CHUNK_SIZE)
                            if not chunk:
                                break
                            yield chunk

                    response = await client.post(
                        self._object_url(key),
                        headers=headers,
                        content=body(),
                    )
                response.raise_for_status()
            return key
        except httpx.HTTPError as error:
            logger.error("supabase_upload_failed", object_key=key, error_type=type(error).__name__)
            raise HTTPException(status_code=502, detail="Document storage service is unavailable.") from error
        finally:
            if temp_path and os.path.exists(temp_path):
                os.remove(temp_path)

    @asynccontextmanager
    async def local_file(self, stored_path: str):
        """Yield a local path, downloading remote objects to a temporary file as needed."""
        if settings.STORAGE_BACKEND == "local":
            yield stored_path
            return

        suffix = Path(stored_path).suffix
        temp_path = ""
        downloaded_size = 0
        try:
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as target:
                temp_path = target.name
                async with httpx.AsyncClient(timeout=httpx.Timeout(120)) as client:
                    async with client.stream(
                        "GET",
                        self._download_url(stored_path),
                        headers=self._headers(),
                    ) as response:
                        response.raise_for_status()
                        async for chunk in response.aiter_bytes(CHUNK_SIZE):
                            downloaded_size += len(chunk)
                            if downloaded_size > self.max_file_size:
                                raise ValueError("Stored document exceeds the configured upload limit.")
                            target.write(chunk)
            yield temp_path
        except httpx.HTTPError as error:
            logger.error(
                "supabase_download_failed",
                object_key=stored_path,
                error_type=type(error).__name__,
            )
            raise RuntimeError("Unable to retrieve the stored document.") from error
        finally:
            if temp_path and os.path.exists(temp_path):
                os.remove(temp_path)

    async def delete(self, stored_path: str) -> None:
        if settings.STORAGE_BACKEND == "local":
            if os.path.exists(stored_path):
                await asyncio.to_thread(os.remove, stored_path)
            return

        bucket_url = (
            f"{settings.SUPABASE_URL.rstrip('/')}/storage/v1/object/"
            f"{quote(settings.SUPABASE_STORAGE_BUCKET, safe='')}"
        )
        async with httpx.AsyncClient(timeout=httpx.Timeout(30)) as client:
            response = await client.delete(
                bucket_url,
                headers=self._headers(),
                json={"prefixes": [stored_path]},
            )
            response.raise_for_status()


def get_document_storage() -> DocumentStorage:
    return DocumentStorage()
