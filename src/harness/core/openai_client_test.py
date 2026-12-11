"""Unit tests for OpenAIChatClient and MockLLMClient."""

import json

import httpx

from harness.core.openai_client import LLMClient, MockLLMClient, OpenAIChatClient
from harness.core.schemas import LLMResponse


async def test_openai_client_parses_tool_calls_and_malformed_json() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        body = json.loads(request.content.decode("utf-8"))
        assert body["model"] == "gpt-4o-mini"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "extra_content": {"google": {"thought_signature": "c2ln"}},
                                    "function": {
                                        "name": "read_file",
                                        "arguments": '{"path": "a.py"}',
                                    },
                                },
                                {
                                    "id": "call_2",
                                    "type": "function",
                                    "function": {
                                        "name": "edit_file",
                                        "arguments": "{bad-json",
                                    },
                                },
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    transport = httpx.MockTransport(handler)
    client = OpenAIChatClient(api_key="test-key", transport=transport)
    assert isinstance(client, LLMClient)

    resp = await client.chat([{"role": "user", "content": "hi"}])
    assert resp.total_tokens == 15
    assert len(resp.tool_calls) == 2
    assert resp.tool_calls[0].arguments == {"path": "a.py"}
    assert resp.tool_calls[0].extra_content == {"google": {"thought_signature": "c2ln"}}
    assert resp.tool_calls[0].parse_error is None
    assert resp.tool_calls[1].parse_error is not None
    assert "Invalid JSON" in resp.tool_calls[1].parse_error


async def test_mock_llm_client_replays_in_order() -> None:
    mock = MockLLMClient([LLMResponse(content="first"), LLMResponse(content="second")])
    assert (await mock.chat([])).content == "first"
    assert (await mock.chat([])).content == "second"
    assert (await mock.chat([])).content == "Done."
