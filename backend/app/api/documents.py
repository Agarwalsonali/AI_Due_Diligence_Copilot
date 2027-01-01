from time import perf_counter

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Optional
from app.database.database import get_db, async_session_maker
from app.database.models import User
from app.core.security import get_current_user
from app.core.config import settings
from app.core.rate_limit import limiter
from app.core.logging import get_logger
from app.database.schemas import DocumentResponse, DocumentUploadResponse
from app.services.document_service import upload_document, get_documents, get_document, delete_document

router = APIRouter(prefix="/api/documents", tags=["documents"])
logger = get_logger("documents_api")


@router.post("/upload", response_model=DocumentUploadResponse)
@limiter.limit(settings.UPLOAD_RATE_LIMIT)
async def upload_document_endpoint(
    request: Request,
    response: Response,
    file: UploadFile = File(...),
    company_id: int = Form(...),
    document_type: str = Form(...),
    filing_date: str = Form(""),
    title: str = Form(""),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Upload a document for processing. Supported types: PDF, DOCX, TXT."""
    started_at = request.scope.get("state", {}).get("upload_started_at", perf_counter())
    logger.info(
        "multipart_parsing_completed",
        file_size_bytes=file.size,
        content_type=file.content_type,
        elapsed_ms=round((perf_counter() - started_at) * 1000, 1),
    )

    # Use filename as title if not provided
    if not title and file.filename:
        title = file.filename.rsplit(".", 1)[0]

    doc = await upload_document(
        file=file,
        company_id=company_id,
        document_type=document_type,
        filing_date=filing_date,
        user_id=user.id,
        title=title,
        db=db,
        db_session_factory=async_session_maker,
    )
    return DocumentUploadResponse(
        id=doc.id,
        file_name=doc.file_name,
        status=doc.processing_status,
        message="Document uploaded and processing started.",
    )


@router.get("", response_model=list[DocumentResponse])
async def list_documents(
    company_id: Optional[int] = Query(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """List documents for a company, optionally filtered."""
    return await get_documents(company_id, user.id, db)


@router.get("/{id}", response_model=DocumentResponse)
async def get_document_endpoint(
    id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Get document details including processing status."""
    return await get_document(id, user.id, db)


@router.delete("/{id}")
async def delete_document_endpoint(
    id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Delete a document and its vectors from Qdrant."""
    await delete_document(id, user.id, db)
    return {"message": "Document deleted successfully."}


@router.post("/{id}/reprocess")
async def reprocess_document_endpoint(
    id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Reprocess a failed document (e.g., after fixing embedding configuration)."""
    from app.database.models import Document
    from app.rag.loader import process_document

    doc = await db.get(Document, id)
    if not doc:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Document not found")
    if doc.user_id != user.id:
        raise HTTPException(status_code=403, detail="Access denied.")
    
    # Reset processing status
    doc.processing_status = "uploaded"
    doc.error_message = None
    await db.commit()
    
    # Start background processing
    import asyncio
    asyncio.create_task(process_document(doc.id, async_session_maker))
    
    return {"message": "Document reprocessing started.", "document_id": id}
