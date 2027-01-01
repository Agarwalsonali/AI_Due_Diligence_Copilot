"""Base LLM provider interface."""

from abc import ABC, abstractmethod
from typing import List, Dict, Any, AsyncIterator


class LLMGenerationError(RuntimeError):
    """Raised when a configured LLM provider cannot generate a response."""

    def __init__(
        self,
        message: str,
        attempted_models: List[str] | None = None,
        retry_after_seconds: float | None = None,
    ):
        super().__init__(message)
        self.attempted_models = attempted_models or []
        self.retry_after_seconds = retry_after_seconds


class BaseLLMProvider(ABC):
    """Abstract base class for LLM providers."""

    @abstractmethod
    async def generate(
        self,
        system_prompt: str,
        user_message: str,
        context_chunks: List[Dict[str, Any]],
        temperature: float = 0.1,
    ) -> Dict[str, Any]:
        """Generate a response with citations.

        Args:
            system_prompt: System prompt for the LLM
            user_message: User question/message
            context_chunks: Retrieved context chunks for RAG
            temperature: Sampling temperature

        Returns:
            Dict with keys:
                - answer: str (generated response)
                - sources: list (citation metadata)
        """
        pass

    @abstractmethod
    async def generate_stream(
        self,
        system_prompt: str,
        user_message: str,
        context_chunks: List[Dict[str, Any]],
        temperature: float = 0.1,
    ) -> AsyncIterator[str]:
        """Generate a streaming response.

        Args:
            system_prompt: System prompt for the LLM
            user_message: User question/message
            context_chunks: Retrieved context chunks for RAG
            temperature: Sampling temperature

        Yields:
            str: Response chunks
        """
        pass

    def _extract_citations(self, text: str, chunks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Extract source citations referenced in the answer text.

        This is a shared utility that can be used by any provider.
        """
        import re
        from app.rag.context import build_source_list

        sources = []
        seen = set()
        available_sources = {
            source["source_id"]: source
            for source in build_source_list(chunks)
        }

        # Collect [source_N] references, including comma-separated groups
        # like [source_2, source_7, source_8] that LLMs commonly emit.
        numbers = []
        for group in re.findall(r'\[(source_\d+(?:\s*,\s*source_\d+)*)\]', text, re.IGNORECASE):
            numbers.extend(re.findall(r'source_(\d+)', group, re.IGNORECASE))
        if not numbers:
            numbers = re.findall(r'\[source_(\d+)\]', text, re.IGNORECASE)
        # Also match [1], [2], etc. as fallback
        if not numbers:
            numbers = re.findall(r'\[(\d+)\]', text)
        matches = numbers

        for m in matches:
            try:
                source_id = f"source_{int(m)}"
                if source_id in available_sources and source_id not in seen:
                    seen.add(source_id)
                    source = available_sources[source_id]
                    sources.append({
                        "source_id": source_id,
                        "document_id": source.get("document_id", 0),
                        "document_title": source.get("document_title", ""),
                        "page_number": source.get("page_number"),
                        "section": source.get("section"),
                        "excerpt": source.get("excerpt", ""),
                    })
            except ValueError:
                pass

        return sources
