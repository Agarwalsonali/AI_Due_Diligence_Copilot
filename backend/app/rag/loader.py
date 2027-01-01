import asyncio
import os
import uuid
from time import perf_counter
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import delete, select
from app.database.models import Document, DocumentChunk, Company
from app.rag.parser import parse_document
from app.rag.chunker import chunk_document
from app.rag.embeddings import get_embedding_service
from app.rag.vector_store import get_vector_store
from app.rag.bm25 import invalidate_bm25_cache
from app.services.storage import get_document_storage
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger("loader")
_processing_lock = asyncio.Lock()


async def process_document(document_id: int, db_session_factory):
    async with _processing_lock:
        await _process_document(document_id, db_session_factory)


async def _process_document(document_id: int, db_session_factory):
    """Orchestrate full document ingestion: parse → chunk → embed → store."""
    async with db_session_factory() as db:
        doc = None
        processing_stage = "load_document"
        try:
            doc = await db.get(Document, document_id)
            if not doc:
                logger.error("document_not_found", document_id=document_id)
                return

            logger.info("processing_started", document_id=document_id)
            doc.processing_status = 'processing'
            doc.error_message = None
            await db.commit()

            # Reprocessing must be idempotent: clear any vectors and chunks
            # left over from a previous attempt before ingesting again.
            processing_stage = "clear_previous_index"
            vector_store = get_vector_store()
            await asyncio.to_thread(vector_store.delete_by_document, document_id)
            await db.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))
            await db.commit()
            invalidate_bm25_cache(company_id=doc.company_id, document_id=document_id)

            # Fetch company name for citation metadata
            company = await db.get(Company, doc.company_id)
            company_name = company.name if company else "Unknown Company"

            # Step 1: Parse document
            processing_stage = "document_extraction"
            extraction_event = (
                "pdf_extraction"
                if doc.file_name.lower().endswith(".pdf")
                else "document_extraction"
            )
            extraction_started_at = perf_counter()
            logger.info(f"{extraction_event}_started", document_id=document_id)
            storage = get_document_storage()
            async with storage.local_file(doc.file_path) as local_path:
                if not os.path.exists(local_path):
                    raise FileNotFoundError(
                        f"Stored file is missing for document {document_id}. Please re-upload it."
                    )
                parsed_doc = await asyncio.to_thread(parse_document, local_path)
            doc.page_count = parsed_doc.total_pages
            logger.info(
                f"{extraction_event}_completed",
                document_id=document_id,
                page_count=parsed_doc.total_pages,
                pages_with_text=len(parsed_doc.pages),
                elapsed_ms=round((perf_counter() - extraction_started_at) * 1000, 1),
            )

            if not parsed_doc.pages:
                raise ValueError("Document contains no extractable text. The PDF may be image-based or empty.")

            # Step 2: Chunk the text
            processing_stage = "chunking"
            chunks = await asyncio.to_thread(
                chunk_document,
                parsed_doc=parsed_doc,
                company_id=doc.company_id,
                company_name=company_name,
                document_id=doc.id,
                document_title=doc.title,
                document_type=doc.document_type,
            )
            logger.info("chunking_complete", document_id=document_id, chunk_count=len(chunks))

            if not chunks:
                raise ValueError("No chunks generated from document text.")

            # Step 3: Generate embeddings
            processing_stage = "embedding"
            embedding_service = get_embedding_service()
            embedding_total_ms = 0.0
            qdrant_elapsed_ms = 0.0
            logger.info(
                "embedding_started",
                document_id=document_id,
                text_count=len(chunks),
                batch_size=settings.EMBEDDING_BATCH_SIZE,
            )
            batch_size = settings.EMBEDDING_BATCH_SIZE
            for start in range(0, len(chunks), batch_size):
                processing_stage = "embedding"
                chunk_batch = chunks[start:start + batch_size]
                batch_embedding_started_at = perf_counter()
                vectors = await embedding_service.embed_texts(
                    [chunk.text for chunk in chunk_batch]
                )
                embedding_elapsed_ms = (
                    perf_counter() - batch_embedding_started_at
                ) * 1000
                embedding_total_ms += embedding_elapsed_ms
                if len(vectors) != len(chunk_batch):
                    raise ValueError("Embedding provider returned an unexpected number of vectors.")
                qdrant_chunks = []
                db_chunks = []

                for chunk, vector in zip(chunk_batch, vectors):
                    vector_id = str(uuid.uuid4())
                    qdrant_chunks.append({
                        "id": vector_id,
                        "vector": vector,
                        "metadata": chunk.metadata,
                    })
                    db_chunks.append(DocumentChunk(
                        document_id=doc.id,
                        company_id=doc.company_id,
                        chunk_index=chunk.chunk_index,
                        text=chunk.text,
                        page_number=chunk.page_number,
                        section=chunk.section,
                        token_count=chunk.token_count,
                        vector_id=vector_id,
                    ))

                processing_stage = "qdrant_indexing"
                qdrant_started_at = perf_counter()
                await asyncio.to_thread(vector_store.upsert_chunks, qdrant_chunks)
                qdrant_elapsed_ms += (perf_counter() - qdrant_started_at) * 1000
                logger.info(
                    "embedding_batch_completed",
                    document_id=document_id,
                    batch_index=start // batch_size,
                    batch_count=len(chunk_batch),
                    elapsed_ms=round(embedding_elapsed_ms, 1),
                )
                db.add_all(db_chunks)

            logger.info(
                "embedding_completed",
                document_id=document_id,
                text_count=len(chunks),
                elapsed_ms=round(embedding_total_ms, 1),
            )
            logger.info(
                "qdrant_indexing_completed",
                document_id=document_id,
                point_count=len(chunks),
                elapsed_ms=round(qdrant_elapsed_ms, 1),
            )

            processing_stage = "database_finalize"
            doc.processing_status = 'completed'
            await db.commit()
            invalidate_bm25_cache(company_id=doc.company_id, document_id=document_id)
            logger.info(
                "processing_complete",
                document_id=document_id,
                page_count=parsed_doc.total_pages,
                chunk_count=len(chunks),
                vector_count=len(chunks),
            )

        except Exception as e:
            logger.error(
                "processing_failed",
                document_id=document_id,
                stage=processing_stage,
                error_type=type(e).__name__,
            )
            if doc:
                try:
                    doc.processing_status = 'failed'
                    doc.error_message = str(e)[:2000]
                    await db.commit()
                except Exception as commit_err:
                    logger.error(
                        "failed_to_update_error_status",
                        document_id=document_id,
                        error_type=type(commit_err).__name__,
                    )
