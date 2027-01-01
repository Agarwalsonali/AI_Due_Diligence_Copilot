import uuid
import asyncio
from time import perf_counter
from datetime import date as date_type
from fastapi import UploadFile, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.database.models import Document, Company
from app.core.config import settings
from app.core.logging import get_logger
from app.rag.loader import process_document
from app.rag.bm25 import invalidate_bm25_cache
from app.services.storage import get_document_storage

logger = get_logger("document_service")

ALLOWED_EXTENSIONS = {"pdf", "docx", "txt"}
ALLOWED_MIME_TYPES = {
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "text/plain",
    "application/msword",
}


async def upload_document(
    file: UploadFile,
    company_id: int,
    document_type: str,
    filing_date: str,
    user_id: int,
    title: str,
    db: AsyncSession,
    db_session_factory,
) -> Document:
    validation_started_at = perf_counter()
    company = await db.get(Company, company_id)
    if not company or company.created_by != user_id:
        raise HTTPException(status_code=403, detail="Access denied to this company.")

    # --- Validate file extension ---
    if not file.filename or "." not in file.filename:
        raise HTTPException(status_code=400, detail="File must have a valid extension (pdf, docx, txt).")
    ext = file.filename.rsplit(".", 1)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '.{ext}'. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}",
        )

    # --- Validate MIME type (when available) ---
    if file.content_type and file.content_type not in ALLOWED_MIME_TYPES:
        # Some clients send generic MIME types; log but don't reject if extension is valid
        logger.warning("unexpected_mime_type", got=file.content_type, filename=file.filename)

    logger.info(
        "upload_validation_completed",
        file_size_bytes=file.size,
        file_type=ext,
        elapsed_ms=round((perf_counter() - validation_started_at) * 1000, 1),
    )

    storage_key = f"{company_id}/{uuid.uuid4()}.{ext}"
    file_path = await get_document_storage().save_upload(file, storage_key)

    # --- Parse filing_date ---
    parsed_filing_date = None
    if filing_date:
        try:
            parsed_filing_date = date_type.fromisoformat(filing_date)
        except ValueError:
            pass  # Leave as None if invalid

    # --- Create DB record ---
    database_started_at = perf_counter()
    try:
        doc = Document(
            company_id=company_id,
            user_id=user_id,
            title=title,
            file_name=file.filename,
            file_path=file_path,
            document_type=document_type,
            filing_date=parsed_filing_date,
            processing_status="uploaded",
        )
        db.add(doc)
        await db.commit()
        await db.refresh(doc)
    except Exception:
        await db.rollback()
        await get_document_storage().delete(file_path)
        raise

    logger.info(
        "database_record_created",
        document_id=doc.id,
        storage_backend=settings.STORAGE_BACKEND,
        file_size_bytes=file.size,
        elapsed_ms=round((perf_counter() - database_started_at) * 1000, 1),
    )

    # --- Start background processing ---
    try:
        asyncio.create_task(process_document(doc.id, db_session_factory))
        logger.info("document_processing_scheduled", document_id=doc.id)
    except Exception as error:
        logger.error(
            "failed_to_start_background_processing",
            document_id=doc.id,
            error_type=type(error).__name__,
        )
        doc.processing_status = "failed"
        doc.error_message = (
            f"Failed to start background processing: {type(error).__name__}"
        )
        await db.commit()

    return doc


async def get_documents(company_id: int | None, user_id: int, db: AsyncSession) -> list[Document]:
    stmt = select(Document).where(Document.user_id == user_id)
    if company_id is not None:
        stmt = stmt.where(Document.company_id == company_id)
    stmt = stmt.order_by(Document.created_at.desc())
    result = await db.execute(stmt)
    return result.scalars().all()


async def get_document(document_id: int, user_id: int, db: AsyncSession) -> Document:
    doc = await db.get(Document, document_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    if doc.user_id != user_id:
        raise HTTPException(status_code=403, detail="Access denied.")
    return doc


async def delete_document(document_id: int, user_id: int, db: AsyncSession):
    doc = await db.get(Document, document_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    if doc.user_id != user_id:
        raise HTTPException(status_code=403, detail="Access denied.")

    from app.rag.vector_store import get_vector_store
    get_vector_store().delete_by_document(document_id)
    await get_document_storage().delete(doc.file_path)

    # Remove the DB record only after external document and vector cleanup succeeds.
    await db.delete(doc)
    await db.commit()
    invalidate_bm25_cache(company_id=doc.company_id, document_id=document_id)
    logger.info("document_deleted", document_id=document_id)
