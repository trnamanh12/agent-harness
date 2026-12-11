"""OpenAI-compatible async chat client and deterministic mock client."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Protocol, runtime_checkable

import httpx

from harness.core.schemas import LLMResponse, ToolCall


@runtime_checkable
class LLMClient(Protocol):
    """Protocol for chat-completion LLM backends."""

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        """Send messages and optional tool schemas, returning a normalized response."""
        ...


def _parse_tool_call(raw: dict[str, Any]) -> ToolCall:
    call_id = str(raw.get("id") or "call_unknown")
    fn = raw.get("function") or {}
    name = str(fn.get("name") or "unknown_tool")
    raw_args = fn.get("arguments")
    extra_raw = raw.get("extra_content")
    extra_content = dict(extra_raw) if isinstance(extra_raw, dict) else None
    if isinstance(raw_args, dict):
        return ToolCall(id=call_id, name=name, arguments=raw_args, extra_content=extra_content)
    if raw_args is None or raw_args == "":
        return ToolCall(id=call_id, name=name, arguments={}, extra_content=extra_content)
    if not isinstance(raw_args, str):
        return ToolCall(
            id=call_id,
            name=name,
            raw_arguments=str(raw_args),
            parse_error="Tool arguments must be a JSON object string.",
            extra_content=extra_content,
        )
    try:
        parsed = json.loads(raw_args)
    except json.JSONDecodeError as exc:
        return ToolCall(
            id=call_id,
            name=name,
            raw_arguments=raw_args,
            parse_error=f"Invalid JSON: {exc}",
            extra_content=extra_content,
        )
    if not isinstance(parsed, dict):
        return ToolCall(
            id=call_id,
            name=name,
            raw_arguments=raw_args,
            parse_error="Tool arguments JSON must decode to an object.",
            extra_content=extra_content,
        )
    return ToolCall(
        id=call_id,
        name=name,
        arguments=parsed,
        raw_arguments=raw_args,
        extra_content=extra_content,
    )


class OpenAIChatClient:
    """Async httpx client for OpenAI-compatible /v1/chat/completions endpoints."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gpt-4o-mini",
        base_url: str = "https://api.openai.com/v1",
        timeout: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
        request_executor: Callable[
            [Callable[[], Awaitable[httpx.Response]]], Awaitable[httpx.Response]
        ]
        | None = None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._transport = transport
        self._request_executor = request_executor

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        payload: dict[str, Any] = {"model": self.model, "messages": messages}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        async with httpx.AsyncClient(
            base_url=self.base_url,
            timeout=self.timeout,
            transport=self._transport,
        ) as client:

            async def _post() -> httpx.Response:
                resp = await client.post("/chat/completions", json=payload, headers=headers)
                resp.raise_for_status()
                return resp

            response = (
                await self._request_executor(_post) if self._request_executor else await _post()
            )
            data = response.json()

        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        usage = data.get("usage") or {}
        raw_calls = message.get("tool_calls") or []
        tool_calls = [_parse_tool_call(tc) for tc in raw_calls]
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or 0)
        total_tokens = int(usage.get("total_tokens") or (prompt_tokens + completion_tokens))
        return LLMResponse(
            content=message.get("content") or "",
            tool_calls=tool_calls,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            finish_reason=str(choice.get("finish_reason") or "stop"),
        )


class MockLLMClient:
    """Deterministic scripted LLM client for offline unit and E2E testing."""

    def __init__(
        self,
        responses: Sequence[LLMResponse]
        | Callable[[list[dict[str, Any]], list[dict[str, Any]] | None], LLMResponse],
    ) -> None:
        self._responses = list(responses) if not callable(responses) else None
        self._responder = responses if callable(responses) else None
        self._index = 0
        self.recorded_calls: list[dict[str, Any]] = []

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        self.recorded_calls.append({"messages": messages, "tools": tools})
        if self._responder is not None:
            return self._responder(messages, tools)
        assert self._responses is not None
        if self._index >= len(self._responses):
            return LLMResponse(content="Done.", total_tokens=10)
        resp = self._responses[self._index]
        self._index += 1
        return resp
