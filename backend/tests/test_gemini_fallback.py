from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest


class FakeAPIError(Exception):
    def __init__(self, status_code, message, headers=None):
        super().__init__(message)
        self.status_code = status_code
        self.response = SimpleNamespace(
            status_code=status_code,
            headers=headers or {},
        )


class FakeModels:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs["model"])
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return SimpleNamespace(text=outcome)


def build_provider(outcomes, max_retries=1):
    from app.services.llm.gemini import GeminiProvider

    provider = GeminiProvider(
        api_key="test-key",
        model="primary-model",
        fallback_models=["fallback-one", "fallback-two"],
        max_retries_per_model=max_retries,
        retry_base_seconds=0.1,
        retry_max_seconds=0.5,
    )
    provider.client = SimpleNamespace(models=FakeModels(outcomes))
    return provider


@pytest.mark.asyncio
async def test_503_retries_once_then_uses_fallback_model():
    provider = build_provider([
        FakeAPIError(503, "503 UNAVAILABLE"),
        FakeAPIError(503, "503 UNAVAILABLE"),
        "Fallback answer [source_1]",
    ])

    with patch("app.services.llm.gemini.asyncio.sleep", new_callable=AsyncMock) as sleep:
        result = await provider.generate("system", "question", [])

    assert result["answer"] == "Fallback answer [source_1]"
    assert provider.client.models.calls == [
        "primary-model",
        "primary-model",
        "fallback-one",
    ]
    sleep.assert_awaited_once()


@pytest.mark.asyncio
async def test_daily_429_skips_same_model_and_falls_back():
    provider = build_provider([
        FakeAPIError(
            429,
            "429 RESOURCE_EXHAUSTED: free tier requests per day quota exhausted",
            headers={"Retry-After": "86400"},
        ),
        "Available fallback answer",
    ])

    with patch("app.services.llm.gemini.asyncio.sleep", new_callable=AsyncMock) as sleep:
        result = await provider.generate("system", "question", [])

    assert result["answer"] == "Available fallback answer"
    assert provider.client.models.calls == ["primary-model", "fallback-one"]
    sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_unavailable_fallback_model_does_not_block_next_model():
    provider = build_provider([
        FakeAPIError(503, "503 UNAVAILABLE"),
        FakeAPIError(404, "404 model not found"),
        "Second fallback answer",
    ], max_retries=0)

    result = await provider.generate("system", "question", [])

    assert result["answer"] == "Second fallback answer"
    assert provider.client.models.calls == [
        "primary-model",
        "fallback-one",
        "fallback-two",
    ]


@pytest.mark.asyncio
async def test_503_retry_after_is_respected():
    provider = build_provider([
        FakeAPIError(503, "503 UNAVAILABLE", headers={"Retry-After": "0.25"}),
        "Recovered answer",
    ])

    with patch("app.services.llm.gemini.asyncio.sleep", new_callable=AsyncMock) as sleep:
        result = await provider.generate("system", "question", [])

    assert result["answer"] == "Recovered answer"
    sleep.assert_awaited_once_with(0.25)
    assert provider.client.models.calls == ["primary-model", "primary-model"]


@pytest.mark.asyncio
async def test_all_models_failing_raises_provider_error():
    from app.services.llm.base import LLMGenerationError

    provider = build_provider([
        FakeAPIError(
            429,
            "429 RESOURCE_EXHAUSTED: daily quota exhausted",
            headers={"Retry-After": "86400"},
        ),
        FakeAPIError(503, "503 UNAVAILABLE"),
        FakeAPIError(503, "503 UNAVAILABLE"),
    ], max_retries=0)

    with pytest.raises(LLMGenerationError, match="temporarily unavailable") as failure:
        await provider.generate("system", "question", [])

    assert failure.value.retry_after_seconds == 86400
    assert provider.client.models.calls == [
        "primary-model",
        "fallback-one",
        "fallback-two",
    ]
