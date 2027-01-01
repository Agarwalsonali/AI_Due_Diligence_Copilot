"""LLM provider factory."""

from functools import lru_cache

from app.core.config import get_settings
from app.core.logging import get_logger
from .base import BaseLLMProvider
from .gemini import GeminiProvider
from .openai import OpenAIProvider

logger = get_logger("llm_factory")


@lru_cache(maxsize=8)
def _get_gemini_provider(
    api_key: str,
    model: str,
    fallback_models: tuple[str, ...],
    max_retries_per_model: int,
    retry_base_seconds: float,
    retry_max_seconds: float,
) -> GeminiProvider:
    """Reuse the Gemini client across requests with the same provider settings."""
    return GeminiProvider(
        api_key=api_key,
        model=model,
        fallback_models=list(fallback_models),
        max_retries_per_model=max_retries_per_model,
        retry_base_seconds=retry_base_seconds,
        retry_max_seconds=retry_max_seconds,
    )


def get_llm_provider() -> BaseLLMProvider:
    """Get LLM provider based on configuration.

    Returns:
        BaseLLMProvider: Configured LLM provider instance

    Raises:
        ValueError: If provider configuration is invalid
    """
    settings = get_settings()
    provider = getattr(settings, "LLM_PROVIDER", "gemini").lower()

    if provider == "gemini":
        # Validate Gemini configuration
        if not hasattr(settings, "GEMINI_API_KEY") or not settings.GEMINI_API_KEY:
            raise ValueError(
                "GEMINI_API_KEY is required when LLM_PROVIDER=gemini. "
                "Please set GEMINI_API_KEY in your environment variables."
            )
        
        model = getattr(settings, "GEMINI_MODEL", "gemini-2.5-flash")
        fallback_models = tuple(
            candidate.strip()
            for candidate in getattr(
                settings,
                "GEMINI_FALLBACK_MODELS",
                "gemini-3.8-flash,gemini-3.5-flash-lite",
            ).split(",")
            if candidate.strip() and candidate.strip() != model.strip()
        )
        max_retries = getattr(settings, "GEMINI_MAX_RETRIES_PER_MODEL", 1)
        retry_base = getattr(settings, "GEMINI_RETRY_BASE_SECONDS", 1.0)
        retry_max = getattr(settings, "GEMINI_RETRY_MAX_SECONDS", 8.0)
        logger.info(
            "using_gemini_provider",
            primary_model=model,
            fallback_models=list(fallback_models),
            max_retries_per_model=max_retries,
        )
        return _get_gemini_provider(
            settings.GEMINI_API_KEY,
            model,
            fallback_models,
            max_retries,
            retry_base,
            retry_max,
        )

    elif provider == "openai":
        # Validate OpenAI configuration
        if not hasattr(settings, "LLM_API_KEY") or not settings.LLM_API_KEY:
            raise ValueError(
                "LLM_API_KEY is required when LLM_PROVIDER=openai. "
                "Please set LLM_API_KEY in your environment variables."
            )
        
        base_url = getattr(settings, "LLM_BASE_URL", "https://api.openai.com/v1")
        model = getattr(settings, "LLM_MODEL", "gpt-4o-mini")
        logger.info("using_openai_provider", model=model, base_url=base_url)
        return OpenAIProvider(api_key=settings.LLM_API_KEY, base_url=base_url, model=model)

    else:
        raise ValueError(
            f"Unsupported LLM provider: {provider}. "
            "Supported providers: gemini, openai"
        )
