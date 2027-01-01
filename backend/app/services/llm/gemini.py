"""Gemini LLM provider with bounded retries and model fallback."""

import asyncio
import random
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

import google.genai
from google.genai import types

from app.core.logging import get_logger
from .base import BaseLLMProvider, LLMGenerationError

logger = get_logger("gemini_provider")
GENERATION_ERROR_MESSAGE = (
    "AI generation is temporarily unavailable across the configured Gemini models. "
    "Please try again later."
)


def _error_text(error: Exception) -> str:
    """Collect provider status details without relying on one SDK error shape."""
    parts = [str(error)]
    for attribute in ("status", "message", "details"):
        value = getattr(error, attribute, None)
        if value is not None:
            parts.append(str(value))
    return " ".join(parts).lower()


def _error_status(error: Exception, message: str) -> Optional[int]:
    response = getattr(error, "response", None)
    for value in (
        getattr(error, "status_code", None),
        getattr(response, "status_code", None),
        getattr(error, "code", None),
    ):
        if isinstance(value, int):
            return value
        if value is not None:
            match = re.search(r"\b(429|503)\b", str(value))
            if match:
                return int(match.group(1))
    match = re.search(r"\b(429|503)\b", message)
    return int(match.group(1)) if match else None


def _delay_from_value(value: Any) -> Optional[float]:
    if isinstance(value, (int, float)):
        return max(0.0, float(value))
    if not isinstance(value, str):
        return None

    text = value.strip()
    try:
        return max(0.0, float(text))
    except ValueError:
        pass

    duration = re.fullmatch(r"(\d+(?:\.\d+)?)(ms|s|m|h)", text, re.IGNORECASE)
    if duration:
        amount = float(duration.group(1))
        unit = duration.group(2).lower()
        return amount / 1000 if unit == "ms" else amount * {
            "s": 1,
            "m": 60,
            "h": 3600,
        }[unit]

    try:
        reset_at = parsedate_to_datetime(text)
        if reset_at.tzinfo is None:
            reset_at = reset_at.replace(tzinfo=timezone.utc)
        return max(0.0, (reset_at - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        try:
            reset_at = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if reset_at.tzinfo is None:
                reset_at = reset_at.replace(tzinfo=timezone.utc)
            return max(0.0, (reset_at - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


def _find_retry_delay(value: Any) -> Optional[float]:
    if isinstance(value, dict):
        for key, nested in value.items():
            normalized_key = str(key).lower()
            if normalized_key in {
                "retrydelay",
                "retry_after",
                "retryafter",
                "resetafter",
                "reset_at",
                "resetat",
                "quotaresettime",
            }:
                parsed = _delay_from_value(nested)
                if parsed is not None and "reset" in normalized_key:
                    try:
                        reset_epoch = float(nested)
                        if reset_epoch > datetime.now(timezone.utc).timestamp():
                            parsed = reset_epoch - datetime.now(timezone.utc).timestamp()
                    except (TypeError, ValueError):
                        pass
                if parsed is not None:
                    return parsed
            parsed = _find_retry_delay(nested)
            if parsed is not None:
                return parsed
    elif isinstance(value, (list, tuple)):
        for nested in value:
            parsed = _find_retry_delay(nested)
            if parsed is not None:
                return parsed
    return None


def _retry_after_seconds(error: Exception, message: str) -> Optional[float]:
    response = getattr(error, "response", None)
    headers = getattr(response, "headers", {}) or {}
    if hasattr(headers, "items"):
        for key, value in headers.items():
            if str(key).lower() in {
                "retry-after",
                "x-ratelimit-reset",
                "x-goog-quota-reset",
            }:
                parsed = _delay_from_value(str(value))
                if parsed is not None and "reset" in str(key).lower():
                    try:
                        reset_epoch = float(value)
                        if reset_epoch > datetime.now(timezone.utc).timestamp():
                            parsed = reset_epoch - datetime.now(timezone.utc).timestamp()
                    except (TypeError, ValueError):
                        pass
                if parsed is not None:
                    return parsed

    for attribute in ("details", "errors"):
        parsed = _find_retry_delay(getattr(error, attribute, None))
        if parsed is not None:
            return parsed

    match = re.search(
        r"(?:reset|retry)(?:s|ing)?\s+(?:in\s+)?(\d+(?:\.\d+)?\s*(?:ms|s|m|h))",
        message,
    )
    if match:
        return _delay_from_value(match.group(1))

    structured = re.search(
        r"""["'](retryDelay|retry_after|retryAfter|resetAfter|resetAt|quotaResetTime)["']\s*:\s*["']([^"']+)["']""",
        message,
    )
    if not structured:
        return None
    value = structured.group(2)
    parsed = _delay_from_value(value)
    if parsed is not None and "reset" in structured.group(1).lower():
        try:
            reset_epoch = float(value)
            if reset_epoch > datetime.now(timezone.utc).timestamp():
                parsed = reset_epoch - datetime.now(timezone.utc).timestamp()
        except ValueError:
            pass
    return parsed


def _is_daily_quota(message: str) -> bool:
    return any(
        marker in message
        for marker in (
            "per_day",
            "per day",
            "perday",
            "daily",
            "free_tier",
            "free tier",
            "requestsperday",
            "tokensperday",
        )
    )


def _next_stream_item(stream: Any) -> Tuple[bool, Any]:
    try:
        return True, next(stream)
    except StopIteration:
        return False, None


class GeminiProvider(BaseLLMProvider):
    """Google Gemini provider sharing one client across configured models."""

    def __init__(
        self,
        api_key: str,
        model: str,
        fallback_models: Optional[List[str]] = None,
        max_retries_per_model: int = 1,
        retry_base_seconds: float = 1.0,
        retry_max_seconds: float = 8.0,
    ):
        if max_retries_per_model < 0:
            raise ValueError("max_retries_per_model cannot be negative.")
        if retry_base_seconds < 0 or retry_max_seconds < 0:
            raise ValueError("Gemini retry delays cannot be negative.")

        model_names = [model, *(fallback_models or [])]
        self.models = list(dict.fromkeys(name.strip() for name in model_names if name.strip()))
        if not self.models:
            raise ValueError("At least one Gemini model must be configured.")
        if len(self.models) > 4:
            raise ValueError("Configure no more than three Gemini fallback models.")
        self.model = self.models[0]
        self.client = google.genai.Client(api_key=api_key)
        self.max_retries_per_model = max_retries_per_model
        self.retry_base_seconds = retry_base_seconds
        self.retry_max_seconds = retry_max_seconds
        logger.info(
            "gemini_provider_initialized",
            primary_model=self.model,
            fallback_models=self.models[1:],
            max_retries_per_model=max_retries_per_model,
        )

    async def _generate_with_fallback(
        self,
        prompt: str,
        temperature: float,
        streaming: bool = False,
    ) -> Tuple[Any, str]:
        attempted_models: List[str] = []
        failures: List[Dict[str, Any]] = []
        retry_after_values: List[float] = []

        for model_index, model in enumerate(self.models):
            attempted_models.append(model)
            logger.info(
                "gemini_model_selected",
                model=model,
                is_fallback=model_index > 0,
                fallback_index=model_index,
            )

            for attempt in range(self.max_retries_per_model + 1):
                try:
                    if streaming:
                        response = await asyncio.to_thread(
                            self._open_stream,
                            model,
                            prompt,
                            temperature,
                        )
                    else:
                        response = await asyncio.to_thread(
                            self.client.models.generate_content,
                            model=model,
                            contents=prompt,
                            config=types.GenerateContentConfig(temperature=temperature),
                        )
                    if not streaming and not getattr(response, "text", None):
                        raise RuntimeError("Gemini returned an empty response.")
                    if streaming and response[1] is None:
                        raise RuntimeError("Gemini returned an empty stream.")

                    logger.info(
                        "gemini_generation_complete",
                        selected_model=model,
                        fallback_used=model_index > 0,
                        attempts=len(failures) + 1,
                        answer_length=len(response.text) if not streaming else None,
                    )
                    return response, model
                except Exception as error:
                    message = _error_text(error)
                    status_code = _error_status(error, message)
                    retry_after = _retry_after_seconds(error, message)
                    if retry_after is not None:
                        retry_after_values.append(retry_after)

                    daily_quota = status_code == 429 and _is_daily_quota(message)
                    transient_429 = (
                        status_code == 429
                        and not daily_quota
                        and retry_after is not None
                        and retry_after <= self.retry_max_seconds
                    )
                    transient = (
                        status_code == 503
                        or transient_429
                        or isinstance(error, (TimeoutError, ConnectionError))
                        or any(
                            marker in message
                            for marker in (
                                "deadline exceeded",
                                "connection reset",
                                "temporarily unavailable",
                            )
                        )
                    )
                    failure_kind = (
                        "daily_quota_exhausted"
                        if daily_quota or (status_code == 429 and not transient_429)
                        else "transient_unavailable"
                        if transient
                        else "model_unavailable"
                        if status_code in {400, 404}
                        else "provider_error"
                    )
                    failures.append({
                        "model": model,
                        "status_code": status_code,
                        "failure_kind": failure_kind,
                    })

                    logger.warning(
                        "gemini_model_attempt_failed",
                        model=model,
                        attempt=attempt + 1,
                        status_code=status_code,
                        failure_kind=failure_kind,
                        retry_after_seconds=retry_after,
                        quota_reset_seconds=retry_after if daily_quota else None,
                        error_type=type(error).__name__,
                    )

                    if failure_kind == "provider_error":
                        break

                    if transient and attempt < self.max_retries_per_model:
                        backoff_cap = min(
                            self.retry_max_seconds,
                            self.retry_base_seconds * (2 ** attempt),
                        )
                        delay = (
                            retry_after
                            if retry_after is not None
                            else random.uniform(0.0, backoff_cap)
                        )
                        if delay <= self.retry_max_seconds:
                            logger.info(
                                "gemini_retry_scheduled",
                                model=model,
                                attempt=attempt + 1,
                                delay_seconds=round(delay, 3),
                                retry_after_respected=retry_after is not None,
                            )
                            await asyncio.sleep(delay)
                            continue
                    break

            last_failure = failures[-1]
            if last_failure["failure_kind"] == "provider_error":
                break
            if model_index < len(self.models) - 1:
                logger.warning(
                    "gemini_fallback_attempt",
                    failed_model=model,
                    next_model=self.models[model_index + 1],
                    failure_kind=last_failure["failure_kind"],
                )

        logger.error(
            "gemini_generation_failed",
            attempted_models=attempted_models,
            model_failures=failures,
            final_result="failed",
        )
        raise LLMGenerationError(
            GENERATION_ERROR_MESSAGE,
            attempted_models=attempted_models,
            retry_after_seconds=max(retry_after_values, default=None),
        )

    def _open_stream(self, model: str, prompt: str, temperature: float) -> Tuple[Any, Any]:
        stream = iter(self.client.models.generate_content_stream(
            model=model,
            contents=prompt,
            config=types.GenerateContentConfig(temperature=temperature),
        ))
        has_first, first = _next_stream_item(stream)
        return stream, first if has_first else None

    async def generate(
        self,
        system_prompt: str,
        user_message: str,
        context_chunks: List[Dict[str, Any]],
        temperature: float = 0.1,
    ) -> Dict[str, Any]:
        """Generate a response with citations, falling back only on transient or quota errors."""
        from app.rag.context import build_context

        context_str = build_context(context_chunks)
        full_prompt = (
            f"{system_prompt}\n\nContext:\n{context_str}\n\nQuestion: {user_message}"
        )
        response, selected_model = await self._generate_with_fallback(
            full_prompt,
            temperature,
        )
        answer = response.text
        sources = self._extract_citations(answer, context_chunks)
        logger.info(
            "gemini_generation_result",
            selected_model=selected_model,
            source_count=len(sources),
            final_result="success",
        )
        return {"answer": answer, "sources": sources}

    async def generate_stream(
        self,
        system_prompt: str,
        user_message: str,
        context_chunks: List[Dict[str, Any]],
        temperature: float = 0.1,
    ) -> AsyncIterator[str]:
        """Generate a stream; use the same selected-model and bounded fallback policy."""
        from app.rag.context import build_context

        context_str = build_context(context_chunks)
        full_prompt = (
            f"{system_prompt}\n\nContext:\n{context_str}\n\nQuestion: {user_message}"
        )
        stream_state, selected_model = await self._generate_with_fallback(
            full_prompt,
            temperature,
            streaming=True,
        )
        logger.info(
            "gemini_stream_started",
            selected_model=selected_model,
            fallback_used=selected_model != self.model,
        )
        stream, first_chunk = stream_state
        if first_chunk.text:
            yield first_chunk.text
        while True:
            has_chunk, chunk = await asyncio.to_thread(_next_stream_item, stream)
            if not has_chunk:
                break
            if chunk.text:
                yield chunk.text
