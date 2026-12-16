"""Native Google GenAI async chat client implementing the LLMClient protocol."""

from __future__ import annotations

import base64
import json
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from google import genai
from google.genai import types

from harness.core.schemas import LLMResponse, ToolCall

ThinkingLevelOption = Literal["low", "medium", "high"]
VALID_THINKING_LEVELS: frozenset[str] = frozenset({"low", "medium", "high"})

_STRIPPED_SCHEMA_KEYS: frozenset[str] = frozenset(
    {"title", "default", "$schema", "additionalProperties"}
)


def _normalize_thinking_level(level: str | None) -> ThinkingLevelOption | None:
    if level is None:
        return None
    normalized = level.strip().lower()
    if normalized not in VALID_THINKING_LEVELS:
        raise ValueError(
            f"Unsupported thinking_level '{level}' (expected 'low', 'medium', or 'high')."
        )
    return normalized  # type: ignore[return-value]


def _encode_thought_signature(sig: bytes | str | None) -> dict[str, Any] | None:
    if not sig:
        return None
    if isinstance(sig, bytes):
        encoded = base64.b64encode(sig).decode("ascii")
    else:
        encoded = str(sig)
    return {"google": {"thought_signature": encoded}}


def _decode_thought_signature(extra_content: Any) -> bytes | None:
    if not isinstance(extra_content, dict):
        return None
    google_meta = extra_content.get("google")
    if not isinstance(google_meta, dict):
        return None
    raw_sig = google_meta.get("thought_signature")
    if isinstance(raw_sig, bytes):
        return raw_sig or None
    if isinstance(raw_sig, str) and raw_sig:
        try:
            return base64.b64decode(raw_sig, validate=True)
        except ValueError:
            return raw_sig.encode("utf-8")
    return None


def _coerce_tool_args(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, dict):
        return dict(raw_args)
    if raw_args is None or raw_args == "":
        return {}
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            return {"_raw_arguments": raw_args}
    return {"_raw_arguments": str(raw_args)}


def _coerce_tool_response(raw_content: Any) -> dict[str, Any]:
    if isinstance(raw_content, dict):
        return dict(raw_content)
    text = str(raw_content or "")
    if text:
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return {"result": text}


def _sanitize_json_schema(schema: Any) -> Any:
    """Normalize OpenAI/Pydantic JSON Schema for Gemini FunctionDeclaration."""
    if isinstance(schema, list):
        return [_sanitize_json_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema

    cleaned: dict[str, Any] = {}
    any_of = schema.get("anyOf")
    if isinstance(any_of, list):
        non_null = [
            branch
            for branch in any_of
            if not (isinstance(branch, dict) and branch.get("type") == "null")
        ]
        if len(non_null) == 1 and isinstance(non_null[0], dict):
            merged = dict(non_null[0])
            for key, val in schema.items():
                if key not in {"anyOf"} and key not in merged:
                    merged[key] = val
            return _sanitize_json_schema(merged)

    for key, val in schema.items():
        if key in _STRIPPED_SCHEMA_KEYS:
            continue
        cleaned[key] = _sanitize_json_schema(val)
    return cleaned


def _translate_tools(tools: list[dict[str, Any]] | None) -> list[types.Tool] | None:
    if not tools:
        return None
    declarations: list[types.FunctionDeclaration] = []
    for tool in tools:
        fn = tool.get("function") if isinstance(tool, dict) else None
        if not isinstance(fn, dict):
            continue
        name = str(fn.get("name") or "")
        if not name:
            continue
        description = str(fn.get("description") or "")
        raw_params = fn.get("parameters")
        sanitized = _sanitize_json_schema(raw_params) if raw_params is not None else None
        declarations.append(
            types.FunctionDeclaration(
                name=name,
                description=description,
                parameters_json_schema=sanitized,
            )
        )
    if not declarations:
        return None
    return [types.Tool(function_declarations=declarations)]


def _translate_messages(
    messages: list[dict[str, Any]],
) -> tuple[str | None, list[types.Content]]:
    """Convert OpenAI-format chat messages into Gemini system_instruction and Contents."""
    system_parts: list[str] = []
    contents: list[types.Content] = []
    idx = 0
    total = len(messages)

    while idx < total:
        msg = messages[idx]
        role = str(msg.get("role") or "")

        if role == "system":
            text = str(msg.get("content") or "").strip()
            if text:
                system_parts.append(text)
            idx += 1
            continue

        if role == "user":
            text = str(msg.get("content") or "")
            contents.append(types.Content(role="user", parts=[types.Part.from_text(text=text)]))
            idx += 1
            continue

        if role == "assistant":
            parts: list[types.Part] = []
            text = str(msg.get("content") or "")
            if text:
                parts.append(types.Part.from_text(text=text))
            for tc in msg.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") or {}
                fn_name = str(fn.get("name") or "unknown_tool")
                fn_id = str(tc.get("id") or "") or None
                fn_args = _coerce_tool_args(fn.get("arguments"))
                sig_bytes = _decode_thought_signature(tc.get("extra_content"))
                part_kwargs: dict[str, Any] = {
                    "function_call": types.FunctionCall(id=fn_id, name=fn_name, args=fn_args)
                }
                if sig_bytes is not None:
                    part_kwargs["thought_signature"] = sig_bytes
                parts.append(types.Part(**part_kwargs))
            if parts:
                contents.append(types.Content(role="model", parts=parts))
            idx += 1
            continue

        if role == "tool":
            # Gemini requires all tool responses for a parallel model turn in one user Content.
            tool_parts: list[types.Part] = []
            while idx < total and messages[idx].get("role") == "tool":
                tmsg = messages[idx]
                tname = str(tmsg.get("name") or "unknown_tool")
                tid = str(tmsg.get("tool_call_id") or "") or None
                tresp = _coerce_tool_response(tmsg.get("content"))
                tool_parts.append(
                    types.Part(
                        function_response=types.FunctionResponse(
                            id=tid,
                            name=tname,
                            response=tresp,
                        )
                    )
                )
                idx += 1
            if tool_parts:
                contents.append(types.Content(role="user", parts=tool_parts))
            continue

        idx += 1

    system_instruction = "\n\n".join(system_parts) if system_parts else None
    return system_instruction, contents


class GeminiChatClient:
    """Async Google GenAI client translating OpenAI-dict history at the adapter edge."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gemini-3.5-flash-lite",
        thinking_level: ThinkingLevelOption | None = None,
        timeout: float = 60.0,
        client: Any | None = None,
        request_executor: Callable[[Callable[[], Awaitable[Any]]], Awaitable[Any]] | None = None,
    ) -> None:
        if client is None and not api_key.strip():
            raise ValueError("api_key must be a non-empty string")
        self.api_key = api_key
        self.model = model
        self.thinking_level = _normalize_thinking_level(thinking_level)
        self.timeout = timeout
        self._request_executor = request_executor
        self._client = (
            client
            if client is not None
            else genai.Client(
                api_key=api_key,
                http_options=types.HttpOptions(timeout=max(1, int(timeout * 1000))),
            )
        )

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        """Send OpenAI-formatted messages/tools via google-genai and normalize the response."""
        system_instruction, contents = _translate_messages(messages)
        gemini_tools = _translate_tools(tools)

        config_kwargs: dict[str, Any] = {}
        if system_instruction is not None:
            config_kwargs["system_instruction"] = system_instruction
        if gemini_tools is not None:
            config_kwargs["tools"] = gemini_tools
        if self.thinking_level is not None:
            config_kwargs["thinking_config"] = types.ThinkingConfig(
                thinking_level=self.thinking_level
            )

        config = types.GenerateContentConfig(**config_kwargs)

        async def _call() -> Any:
            return await self._client.aio.models.generate_content(
                model=self.model,
                contents=contents,
                config=config,
            )

        response = await self._request_executor(_call) if self._request_executor else await _call()
        return self._parse_response(response)

    def _parse_response(self, response: Any) -> LLMResponse:
        candidates = getattr(response, "candidates", None) or []
        candidate = candidates[0] if candidates else None
        content_obj = getattr(candidate, "content", None)
        parts = getattr(content_obj, "parts", None) or []

        text_chunks: list[str] = []
        tool_calls: list[ToolCall] = []
        for idx, part in enumerate(parts):
            text = getattr(part, "text", None)
            if text and not getattr(part, "thought", False):
                text_chunks.append(str(text))

            fc = getattr(part, "function_call", None)
            if fc is not None:
                call_id = str(getattr(fc, "id", None) or f"gemini_call_{idx}")
                name = str(getattr(fc, "name", None) or "unknown_tool")
                raw_args = getattr(fc, "args", None)
                args = dict(raw_args) if isinstance(raw_args, dict) else {}
                extra = _encode_thought_signature(getattr(part, "thought_signature", None))
                tool_calls.append(
                    ToolCall(
                        id=call_id,
                        name=name,
                        arguments=args,
                        extra_content=extra,
                    )
                )

        usage = getattr(response, "usage_metadata", None)
        prompt_tokens = int(getattr(usage, "prompt_token_count", None) or 0)
        completion_tokens = int(
            getattr(usage, "candidates_token_count", None)
            or getattr(usage, "response_token_count", None)
            or 0
        )
        total_tokens = int(
            getattr(usage, "total_token_count", None) or (prompt_tokens + completion_tokens)
        )

        raw_finish = getattr(candidate, "finish_reason", None)
        finish_reason = (
            "tool_calls"
            if tool_calls
            else str(getattr(raw_finish, "value", raw_finish) or "stop").lower()
        )
        return LLMResponse(
            content="".join(text_chunks),
            tool_calls=tool_calls,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            finish_reason=finish_reason,
        )
