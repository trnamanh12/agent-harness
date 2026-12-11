"""Unit tests for CLI parser and report command."""

from pathlib import Path

import pytest

from harness.cli.main import build_llm_client, build_parser, main, resolve_provider
from harness.core.gemini_client import GeminiChatClient
from harness.core.openai_client import OpenAIChatClient


def test_cli_parser_and_missing_report_returns_1(tmp_path: Path) -> None:
    parser = build_parser()
    parsed = parser.parse_args(["run", "Fix tests", "--non-interactive", "--max-steps", "5"])
    assert parsed.goal == "Fix tests"
    assert parsed.non_interactive is True
    assert parsed.max_steps == 5
    assert parsed.provider == "auto"
    assert parsed.thinking_level is None

    exit_code = main(["report", "--log", str(tmp_path / "missing.jsonl")])
    assert exit_code == 1


def test_cli_parser_supports_resume_without_positional_goal() -> None:
    parser = build_parser()
    parsed = parser.parse_args(["run", "--resume", "abc123", "--non-interactive"])
    assert parsed.resume_session_id == "abc123"
    assert parsed.goal is None
    assert parsed.non_interactive is True


def test_cli_provider_routing_and_strict_gemini_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parser = build_parser()
    parsed = parser.parse_args(
        [
            "run",
            "Inspect",
            "--provider",
            "gemini",
            "--model",
            "gemini-2.5-flash",
            "--thinking-level",
            "medium",
        ]
    )
    assert parsed.provider == "gemini"
    assert parsed.thinking_level == "medium"

    assert resolve_provider("auto", "gemini-3-pro") == "gemini"
    assert resolve_provider("auto", "gpt-4o-mini") == "openai"

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("GOOGLE_API_KEY", "should-not-be-used")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-only")
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        build_llm_client(model="gemini-2.5-flash", provider="auto", thinking_level="low")

    monkeypatch.setenv("GEMINI_API_KEY", "AIza-test-key")
    gemini_client = build_llm_client(
        model="gemini-2.5-flash",
        provider="auto",
        thinking_level="high",
    )
    assert isinstance(gemini_client, GeminiChatClient)
    assert gemini_client.thinking_level == "high"

    with pytest.raises(ValueError, match="base-url"):
        build_llm_client(
            model="gemini-2.5-flash",
            provider="gemini",
            base_url="http://localhost:8000/v1",
        )

    openai_client = build_llm_client(model="gpt-4o-mini", provider="auto")
    assert isinstance(openai_client, OpenAIChatClient)

    with pytest.raises(ValueError, match="thinking-level"):
        build_llm_client(model="gpt-4o-mini", provider="openai", thinking_level="low")
