"""Exponential backoff retry with jitter for transient HTTP errors."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable

import httpx
from google.genai import errors as genai_errors

TRANSIENT_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})


def is_transient_httpx_error(exc: BaseException) -> bool:
    """Return True for transient network/HTTP errors or transient Gemini APIError codes."""
    if isinstance(exc, httpx.TransportError):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in TRANSIENT_STATUS_CODES
    if isinstance(exc, genai_errors.APIError):
        return exc.code in TRANSIENT_STATUS_CODES
    return False


async def retry_with_jitter[T](
    fn: Callable[[], Awaitable[T]],
    *,
    max_attempts: int = 3,
    base_delay: float = 0.2,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    is_retryable: Callable[[BaseException], bool] = is_transient_httpx_error,
) -> T:
    """Retry fn up to max_attempts on transient errors with exponential backoff + jitter."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")

    last_exc: BaseException | None = None
    for attempt in range(max_attempts):
        try:
            return await fn()
        except Exception as exc:
            last_exc = exc
            if not is_retryable(exc) or attempt == max_attempts - 1:
                raise
            delay = base_delay * (2**attempt) + random.uniform(0.0, base_delay)
            await sleep_fn(delay)

    assert last_exc is not None
    raise last_exc
