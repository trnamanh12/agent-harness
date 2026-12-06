"""Unit tests for retry_with_jitter."""

import httpx
import pytest

from harness.resilience.retry import retry_with_jitter


async def test_retry_succeeds_after_transient_429_and_503() -> None:
    attempts = 0
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async def flaky() -> str:
        nonlocal attempts
        attempts += 1
        req = httpx.Request("POST", "https://api.example.com/v1/chat/completions")
        if attempts == 1:
            raise httpx.HTTPStatusError("rate limit", request=req, response=httpx.Response(429))
        if attempts == 2:
            raise httpx.HTTPStatusError("unavailable", request=req, response=httpx.Response(503))
        return "ok"

    result = await retry_with_jitter(flaky, max_attempts=3, base_delay=0.1, sleep_fn=fake_sleep)
    assert result == "ok"
    assert attempts == 3
    assert len(sleeps) == 2


async def test_retry_fails_fast_on_non_transient_400_and_401() -> None:
    for status in (400, 401, 403, 404):
        attempts = 0

        async def bad_call(code: int = status) -> str:
            nonlocal attempts
            attempts += 1
            req = httpx.Request("POST", "https://api.example.com/v1/chat/completions")
            raise httpx.HTTPStatusError("client err", request=req, response=httpx.Response(code))

        with pytest.raises(httpx.HTTPStatusError):
            await retry_with_jitter(bad_call, max_attempts=3)
        assert attempts == 1
