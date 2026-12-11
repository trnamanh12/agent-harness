"""Unit tests for native GeminiChatClient adapter."""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import types

from harness.core.gemini_client import GeminiChatClient
from harness.core.openai_client import LLMClient


class _FakeAsyncModels:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def generate_content(
        self,
        *,
        model: str,
        contents: list[types.Content],
        config: types.GenerateContentConfig,
    ) -> Any:
        self.calls.append({"model": model, "contents": contents, "config": config})
        return self._responses.pop(0)


def _make_fake_client(responses: list[Any]) -> tuple[Any, _FakeAsyncModels]:
    models = _FakeAsyncModels(responses)
    fake_client = SimpleNamespace(aio=SimpleNamespace(models=models))
    return fake_client, models


def test_gemini_client_validates_key_and_thinking_level() -> None:
    with pytest.raises(ValueError, match="api_key"):
        GeminiChatClient(api_key="   ")

    fake_client, _ = _make_fake_client([])
    with pytest.raises(ValueError, match="thinking_level"):
        GeminiChatClient(api_key="k", thinking_level="extreme", client=fake_client)  # type: ignore[arg-type]

    for lvl in ("low", "medium", "high"):
        c = GeminiChatClient(api_key="k", thinking_level=lvl, client=fake_client)  # type: ignore[arg-type]
        assert c.thinking_level == lvl
        assert isinstance(c, LLMClient)


async def test_gemini_client_translates_tools_thinking_and_thought_signature_roundtrip() -> None:
    sig_bytes = b"\xde\xad\xbe\xef_sig"
    turn1_resp = SimpleNamespace(
        candidates=[
            SimpleNamespace(
                finish_reason="STOP",
                content=SimpleNamespace(
                    parts=[
                        SimpleNamespace(
                            text="internal reasoning", thought=True, function_call=None
                        ),
                        SimpleNamespace(
                            text=None,
                            thought=False,
                            thought_signature=sig_bytes,
                            function_call=SimpleNamespace(
                                id="call_g1",
                                name="read_file",
                                args={"path": "app.py", "start_line": 1},
                            ),
                        ),
                        SimpleNamespace(
                            text=None,
                            thought=False,
                            thought_signature=None,
                            function_call=SimpleNamespace(
                                id=None,
                                name="repo_map",
                                args={},
                            ),
                        ),
                    ]
                ),
            )
        ],
        usage_metadata=SimpleNamespace(
            prompt_token_count=40,
            candidates_token_count=15,
            total_token_count=55,
        ),
    )
    turn2_resp = SimpleNamespace(
        candidates=[
            SimpleNamespace(
                finish_reason="STOP",
                content=SimpleNamespace(
                    parts=[SimpleNamespace(text="All fixed.", thought=False, function_call=None)]
                ),
            )
        ],
        usage_metadata=SimpleNamespace(
            prompt_token_count=70,
            candidates_token_count=10,
            total_token_count=80,
        ),
    )

    fake_client, models = _make_fake_client([turn1_resp, turn2_resp])
    client = GeminiChatClient(
        api_key="test-key",
        model="gemini-2.5-pro",
        thinking_level="high",
        client=fake_client,
    )

    tools = [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Read bounded lines",
                "parameters": {
                    "type": "object",
                    "title": "read_fileArguments",
                    "properties": {
                        "path": {"type": "string", "title": "Path"},
                        "end_line": {
                            "anyOf": [{"type": "integer"}, {"type": "null"}],
                            "default": None,
                            "title": "End Line",
                        },
                    },
                    "required": ["path"],
                },
            },
        }
    ]

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "Base prompt"},
        {"role": "system", "content": "Repo memory"},
        {"role": "user", "content": "Inspect app.py"},
    ]
    r1 = await client.chat(messages, tools=tools)
    assert r1.content == ""
    assert r1.finish_reason == "tool_calls"
    assert r1.prompt_tokens == 40
    assert r1.completion_tokens == 15
    assert r1.total_tokens == 55
    assert len(r1.tool_calls) == 2
    assert r1.tool_calls[0].id == "call_g1"
    assert r1.tool_calls[1].id == "gemini_call_2"
    expected_b64 = base64.b64encode(sig_bytes).decode("ascii")
    assert r1.tool_calls[0].extra_content == {"google": {"thought_signature": expected_b64}}

    # Ensure JSON serialization (e.g. SQLite SessionStore) preserves extra_content cleanly.
    serialized_assistant = {
        "role": "assistant",
        "content": r1.content,
        "tool_calls": [
            {
                "id": tc.id,
                "type": "function",
                "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
                **({"extra_content": tc.extra_content} if tc.extra_content else {}),
            }
            for tc in r1.tool_calls
        ],
    }
    reloaded_assistant = json.loads(json.dumps(serialized_assistant))
    messages.extend(
        [
            reloaded_assistant,
            {"role": "tool", "tool_call_id": "call_g1", "name": "read_file", "content": "1: x = 1"},
            {
                "role": "tool",
                "tool_call_id": "gemini_call_2",
                "name": "repo_map",
                "content": json.dumps({"files": ["app.py"]}),
            },
        ]
    )

    r2 = await client.chat(messages, tools=tools)
    assert r2.content == "All fixed."
    assert r2.finish_reason == "stop"

    call1_cfg = models.calls[0]["config"]
    assert call1_cfg.system_instruction == "Base prompt\n\nRepo memory"
    assert call1_cfg.thinking_config is not None
    assert call1_cfg.thinking_config.thinking_level == types.ThinkingLevel.HIGH
    decl = call1_cfg.tools[0].function_declarations[0]
    assert decl.parameters_json_schema == {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "end_line": {"type": "integer"},
        },
        "required": ["path"],
    }

    call2_contents = models.calls[1]["contents"]
    assert [c.role for c in call2_contents] == ["user", "model", "user"]
    model_parts = call2_contents[1].parts
    assert model_parts[0].thought_signature == sig_bytes
    assert model_parts[0].function_call.name == "read_file"
    # Parallel tool messages must be grouped into a single user Content with 2 FunctionResponses.
    tool_resp_parts = call2_contents[2].parts
    assert len(tool_resp_parts) == 2
    assert tool_resp_parts[0].function_response.response == {"result": "1: x = 1"}
    assert tool_resp_parts[1].function_response.response == {"files": ["app.py"]}
