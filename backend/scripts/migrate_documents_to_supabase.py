"""Copy existing local document files into the configured Supabase bucket."""

import asyncio
import mimetypes
import os
from pathlib import Path

from fastapi import UploadFile
from starlette.datastructures import Headers
from sqlalchemy import select

from app.core.config import settings
from app.database.database import async_session_maker
from app.database.models import Document
from app.services.storage import get_document_storage


async def migrate_documents() -> None:
    if settings.STORAGE_BACKEND != "supabase":
        raise RuntimeError("Set STORAGE_BACKEND=supabase before running this migration.")

    storage = get_document_storage()
    migrated = 0
    async with async_session_maker() as db:
        result = await db.execute(select(Document).order_by(Document.id))
        documents = result.scalars().all()
        for document in documents:
            if not os.path.isfile(document.file_path):
                normalized_path = document.file_path.replace("\\", "/")
                if normalized_path.startswith(f"{document.company_id}/"):
                    continue
                raise FileNotFoundError(
                    f"Local source file for document {document.id} is missing: "
                    f"{document.file_path}"
                )

            source_path = Path(document.file_path)
            object_key = f"{document.company_id}/{source_path.name}"
            content_type = mimetypes.guess_type(source_path.name)[0] or "application/octet-stream"
            with source_path.open("rb") as source:
                upload = UploadFile(
                    filename=source_path.name,
                    file=source,
                    headers=Headers({"content-type": content_type}),
                )
                document.file_path = await storage.save_upload(upload, object_key)

            await db.commit()
            migrated += 1
            print(f"Migrated document id={document.id}")

    print(f"Migration complete: {migrated} local document(s) copied.")


if __name__ == "__main__":
    asyncio.run(migrate_documents())
