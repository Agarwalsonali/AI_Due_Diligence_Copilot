"""Local embedding provider using FastEmbed's CPU/ONNX runtime."""

import asyncio
from typing import List
from fastembed import TextEmbedding
from app.core.config import settings
from app.core.logging import get_logger
from .base import BaseEmbeddingProvider

logger = get_logger("local_embeddings")


class LocalEmbeddingProvider(BaseEmbeddingProvider):
    """Local embedding provider using FastEmbed and ONNX Runtime.

    This provider runs entirely locally without requiring external API calls.
    """

    def __init__(self, model_name: str = "all-MiniLM-L6-v2"):
        """Initialize the local embedding model.

        Args:
            model_name: Name of a model supported by FastEmbed
        """
        if model_name == "all-MiniLM-L6-v2":
            model_name = "sentence-transformers/all-MiniLM-L6-v2"
        supported = TextEmbedding.list_supported_models()
        model_info = next((item for item in supported if item["model"] == model_name), None)
        if model_info is None:
            raise ValueError(f"FastEmbed does not support embedding model '{model_name}'.")

        logger.info("loading_local_model", model=model_name)
        self.model = TextEmbedding(
            model_name=model_name,
            cache_dir=settings.MODEL_CACHE_DIR,
            threads=1,
        )
        self.dimension = int(model_info["dim"])
        self._inference_lock = asyncio.Lock()
        logger.info("model_loaded", model=model_name, dimension=self.dimension)

    def _encode(self, texts: List[str]) -> List[List[float]]:
        return [
            embedding.tolist()
            for embedding in self.model.embed(
                texts,
                batch_size=settings.EMBEDDING_BATCH_SIZE,
                parallel=None,
            )
        ]

    async def embed_texts(self, texts: List[str]) -> List[List[float]]:
        """Generate embeddings for a list of texts.

        Args:
            texts: List of text strings to embed

        Returns:
            List of embedding vectors
        """
        if not texts:
            return []

        async with self._inference_lock:
            embedding_list = await asyncio.to_thread(self._encode, texts)

        logger.info("texts_embedded", count=len(texts), dimension=self.dimension)
        return embedding_list

    async def embed_query(self, query: str) -> List[float]:
        """Generate embedding for a single query string.

        Args:
            query: Query string to embed

        Returns:
            Embedding vector
        """
        async with self._inference_lock:
            embedding = await asyncio.to_thread(self._encode, [query])

        logger.info("query_embedded", dimension=self.dimension)
        return embedding[0]

    def get_dimension(self) -> int:
        """Get the dimension of the embedding vectors.

        Returns:
            Integer dimension of the embedding vectors
        """
        return self.dimension
