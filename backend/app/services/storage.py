"""Local and Supabase-backed document storage."""

import asyncio
import os
import re
import shutil
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from time import perf_counter
from urllib.parse import quote

import httpx
from fastapi import HTTPException, UploadFile

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger("document_storage")

CHUNK_SIZE = 1024 * 1024
MAX_ERROR_BODY_LENGTH = 2000
UPLOAD_CONTENT_TYPES = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pdf": "application/pdf",
    ".txt": "text/plain",
}

_BEARER_TOKEN_PATTERN = re.compile(r"(?i)\bBearer\s+[^\"'\s,}]+")
_SUPABASE_KEY_PATTERN = re.compile(
    r"(?i)\bsb_(?:secret|publishable)_[A-Za-z0-9_-]+"
)
_JWT_PATTERN = re.compile(
    r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"
)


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
        headers = {"apikey": token}
        if not token.startswith(("sb_secret_", "sb_publishable_")):
            headers["Authorization"] = f"Bearer {token}"
        return headers

    @staticmethod
    def _sanitize_error_body(response: httpx.Response) -> str:
        body = response.text
        token = settings.SUPABASE_SERVICE_ROLE_KEY
        if token:
            body = body.replace(token, "[REDACTED]")
        body = _BEARER_TOKEN_PATTERN.sub("Bearer [REDACTED]", body)
        body = _SUPABASE_KEY_PATTERN.sub("[REDACTED]", body)
        body = _JWT_PATTERN.sub("[REDACTED]", body)
        return body[:MAX_ERROR_BODY_LENGTH]

    def _log_http_error(
        self,
        operation: str,
        object_key: str,
        error: httpx.HTTPError,
        elapsed_ms: float | None = None,
    ) -> None:
        response = error.response if isinstance(error, httpx.HTTPStatusError) else None
        logger.error(
            f"supabase_{operation}_failed",
            object_key=object_key,
            error_type=type(error).__name__,
            status_code=response.status_code if response else None,
            response_body=self._sanitize_error_body(response) if response else None,
            elapsed_ms=elapsed_ms,
        )

    async def save_upload(self, upload: UploadFile, key: str) -> str:
        """Validate and stage an upload, then persist it to the selected backend."""
        staging_started_at = perf_counter()
        supabase_started_at = None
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
                    await asyncio.to_thread(staged.write, chunk)

            logger.info(
                "file_read_completed",
                file_size_bytes=size,
                elapsed_ms=round((perf_counter() - staging_started_at) * 1000, 1),
            )

            if size == 0:
                raise HTTPException(status_code=400, detail="Uploaded file is empty.")

            if settings.STORAGE_BACKEND == "local":
                destination = os.path.join(settings.UPLOAD_DIR, *key.split("/"))
                os.makedirs(os.path.dirname(destination), exist_ok=True)
                await asyncio.to_thread(shutil.move, temp_path, destination)
                temp_path = ""
                return destination

            headers = self._headers()
            suffix = Path(upload.filename or key).suffix.lower()
            headers.update({
                "Content-Type": UPLOAD_CONTENT_TYPES.get(
                    suffix,
                    upload.content_type or "application/octet-stream",
                ),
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

                    supabase_started_at = perf_counter()
                    logger.info(
                        "supabase_upload_started",
                        file_size_bytes=size,
                        staging_elapsed_ms=round(
                            (supabase_started_at - staging_started_at) * 1000,
                            1,
                        ),
                    )
                    response = await client.post(
                        self._object_url(key),
                        headers=headers,
                        content=body(),
                    )
                response.raise_for_status()
                logger.info(
                    "supabase_upload_completed",
                    file_size_bytes=size,
                    status_code=response.status_code,
                    elapsed_ms=round((perf_counter() - supabase_started_at) * 1000, 1),
                )
            return key
        except httpx.HTTPStatusError as error:
            elapsed_ms = (
                round((perf_counter() - supabase_started_at) * 1000, 1)
                if supabase_started_at is not None
                else None
            )
            self._log_http_error("upload", key, error, elapsed_ms)
            raise HTTPException(status_code=502, detail="Document storage service is unavailable.") from error
        except httpx.HTTPError as error:
            elapsed_ms = (
                round((perf_counter() - supabase_started_at) * 1000, 1)
                if supabase_started_at is not None
                else None
            )
            self._log_http_error("upload", key, error, elapsed_ms)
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
                        if response.is_error:
                            await response.aread()
                        response.raise_for_status()
                        async for chunk in response.aiter_bytes(CHUNK_SIZE):
                            downloaded_size += len(chunk)
                            if downloaded_size > self.max_file_size:
                                raise ValueError("Stored document exceeds the configured upload limit.")
                            await asyncio.to_thread(target.write, chunk)
            yield temp_path
        except httpx.HTTPError as error:
            self._log_http_error("download", stored_path, error)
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
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(30)) as client:
                response = await client.request(
                    "DELETE",
                    bucket_url,
                    headers=self._headers(),
                    json={"prefixes": [stored_path]},
                )
                response.raise_for_status()
        except httpx.HTTPError as error:
            self._log_http_error("delete", stored_path, error)
            raise


def get_document_storage() -> DocumentStorage:
    return DocumentStorage()
