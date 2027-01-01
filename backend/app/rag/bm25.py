"""BM25 keyword search over document chunks.

Operates on chunks stored in PostgreSQL. Supports:
- Lazy index building with caching
- Filtering by company_id and document_id
- Rebuild when index is stale
"""
import time
import re
from typing import List, Dict, Any, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.database.models import Document, DocumentChunk
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger("bm25")

# Simple in-process cache
_index_cache: Dict[tuple, Any] = {}
_index_timestamps: Dict[tuple, float] = {}
_CACHE_TTL_SECONDS = 300  # 5 minutes
_MAX_CACHED_INDEXES = 2


class BM25Index:
    """A BM25 search index over document chunks."""

    def __init__(
        self,
        chunks: List[DocumentChunk],
        tokenized_corpus: List[List[str]],
        document_titles: Optional[Dict[int, str]] = None,
    ):
        self.chunks = chunks
        self.tokenized_corpus = tokenized_corpus
        self.document_titles = document_titles or {}
        self._bm25 = None

    def _get_bm25(self):
        if self._bm25 is None:
            from rank_bm25 import BM25Okapi
            self._bm25 = BM25Okapi(self.tokenized_corpus)
        return self._bm25

    def search(self, query: str, top_k: int = 20) -> List[Dict[str, Any]]:
        """Search the index and return ranked results."""
        if not self.chunks:
            return []

        bm25 = self._get_bm25()
        query_tokens = _tokenize(query)
        if not query_tokens:
            return []
        scores = bm25.get_scores(query_tokens)
        query_term_set = set(query_tokens)

        # Keep actual term matches even when the corpus is too small for BM25
        # to produce a positive IDF score.
        scored = [
            (chunk, float(score))
            for chunk, tokens, score in zip(self.chunks, self.tokenized_corpus, scores)
            if query_term_set.intersection(tokens)
        ]
        scored.sort(key=lambda x: x[1], reverse=True)
        scored = scored[:top_k]

        # Normalize scores to 0-1 range
        if scored:
            min_score = min(score for _, score in scored)
            max_score = max(score for _, score in scored)
            score_range = max_score - min_score
            if score_range > 0:
                scored = [(chunk, (score - min_score) / score_range) for chunk, score in scored]
            else:
                scored = [(chunk, 1.0) for chunk, _ in scored]

        return [
            {
                "payload": {
                    "text": chunk.text,
                    "company_id": chunk.company_id,
                    "document_id": chunk.document_id,
                    "document_title": self.document_titles.get(chunk.document_id, "Unknown Document"),
                    "page_number": chunk.page_number,
                    "section": chunk.section,
                    "chunk_index": chunk.chunk_index,
                    "vector_id": chunk.vector_id,
                },
                "score": score,
                "retrieval_method": "bm25",
            }
            for chunk, score in scored
        ]


def _tokenize(text: str) -> List[str]:
    """Split text into lowercase alphanumeric tokens."""
    return re.findall(r"\w+", text.lower())


async def build_bm25_index(
    db: AsyncSession,
    company_id: Optional[int] = None,
    document_id: Optional[int] = None,
    document_ids: Optional[List[int]] = None,
) -> BM25Index:
    """Build a BM25 index from document chunks in the database."""
    cache_key = (company_id, tuple(document_ids) if document_ids is not None else None, document_id)
    now = time.time()

    expired_keys = [
        key for key, timestamp in _index_timestamps.items()
        if now - timestamp >= _CACHE_TTL_SECONDS
    ]
    for key in expired_keys:
        _index_cache.pop(key, None)
        _index_timestamps.pop(key, None)

    # Check cache
    if cache_key in _index_cache and (now - _index_timestamps.get(cache_key, 0)) < _CACHE_TTL_SECONDS:
        cached_index = _index_cache.pop(cache_key)
        _index_cache[cache_key] = cached_index
        _index_timestamps[cache_key] = now
        logger.info("bm25_cache_hit", cache_key=cache_key)
        return cached_index

    # Query chunks
    stmt = (
        select(DocumentChunk, Document.title)
        .join(Document, Document.id == DocumentChunk.document_id)
        .order_by(DocumentChunk.id.desc())
        .limit(settings.BM25_MAX_CHUNKS)
    )
    if company_id is not None:
        stmt = stmt.where(DocumentChunk.company_id == company_id)
    if document_id is not None:
        stmt = stmt.where(DocumentChunk.document_id == document_id)
    if document_ids is not None:
        stmt = stmt.where(DocumentChunk.document_id.in_(document_ids))

    result = await db.execute(stmt)
    rows = result.all()
    chunks = [row[0] for row in rows]

    if not chunks:
        empty = BM25Index(chunks=[], tokenized_corpus=[])
        return empty

    document_titles = {chunk.document_id: title for chunk, title in rows}
    tokenized_corpus = [_tokenize(chunk.text) for chunk in chunks]
    index = BM25Index(
        chunks=chunks,
        tokenized_corpus=tokenized_corpus,
        document_titles=document_titles,
    )

    # Cache it
    _index_cache[cache_key] = index
    _index_timestamps[cache_key] = now
    while len(_index_cache) > _MAX_CACHED_INDEXES:
        oldest_key = next(iter(_index_cache))
        _index_cache.pop(oldest_key, None)
        _index_timestamps.pop(oldest_key, None)

    logger.info(
        "bm25_index_built",
        chunk_count=len(chunks),
        company_id=company_id,
        document_id=document_id,
        document_ids=document_ids,
        max_chunks=settings.BM25_MAX_CHUNKS,
    )
    return index


def invalidate_bm25_cache(company_id: Optional[int] = None, document_id: Optional[int] = None):
    """Invalidate cached BM25 indices. Called after document add/delete."""
    if company_id is None and document_id is None:
        _index_cache.clear()
        _index_timestamps.clear()
        logger.info("bm25_cache_cleared_all")
        return

    # Clear all keys that match (simple: clear all since we can't partial-match easily)
    _index_cache.clear()
    _index_timestamps.clear()
    logger.info("bm25_cache_cleared")
