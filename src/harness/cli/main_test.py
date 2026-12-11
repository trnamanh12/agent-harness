"""Unit tests for CLI parser and report command."""

import os
from pathlib import Path

import pytest

from harness.cli.main import (
    build_llm_client,
    build_parser,
    load_harness_env,
    main,
    resolve_provider,
)
from harness.core.gemini_client import GeminiChatClient
from harness.core.openai_client import MockLLMClient, OpenAIChatClient
from harness.core.schemas import LLMResponse


def test_cli_parser_and_missing_report_returns_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(os, "environ", dict(os.environ))
    monkeypatch.chdir(tmp_path)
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


def test_dotenv_loading_respects_shell_precedence_and_populates_cli_defaults(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(os, "environ", dict(os.environ))
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "GEMINI_API_KEY=from-dotenv",
                "HARNESS_PROVIDER=gemini",
                "HARNESS_MODEL=gemini-3-flash-preview",
                "HARNESS_THINKING_LEVEL=low",
                "HARNESS_MAX_STEPS=7",
                "HARNESS_MAX_TOKENS=12345",
                "HARNESS_NON_INTERACTIVE=true",
                "HARNESS_LOG=custom.jsonl",
            ]
        ),
        encoding="utf-8",
    )
    for key in (
        "GEMINI_API_KEY",
        "HARNESS_PROVIDER",
        "HARNESS_MODEL",
        "HARNESS_THINKING_LEVEL",
        "HARNESS_MAX_STEPS",
        "HARNESS_MAX_TOKENS",
        "HARNESS_NON_INTERACTIVE",
        "HARNESS_LOG",
    ):
        monkeypatch.delenv(key, raising=False)

    # Shell env var must take precedence over .env (override=False).
    monkeypatch.setenv("HARNESS_THINKING_LEVEL", "high")
    monkeypatch.chdir(tmp_path)

    loaded = load_harness_env()
    assert loaded is not None and loaded.resolve() == env_file.resolve()

    parsed = build_parser().parse_args(["run", "Check dotenv defaults"])
    assert parsed.provider == "gemini"
    assert parsed.model == "gemini-3-flash-preview"
    assert parsed.thinking_level == "high"
    assert parsed.max_steps == 7
    assert parsed.max_tokens == 12345
    assert parsed.non_interactive is True
    assert parsed.log == Path("custom.jsonl")

    # End-to-end main() honors --env-file without needing lengthy CLI flags.
    custom_env = tmp_path / "custom.env"
    custom_env.write_text("HARNESS_MAX_STEPS=3\nHARNESS_NON_INTERACTIVE=true\n", encoding="utf-8")
    monkeypatch.delenv("HARNESS_MAX_STEPS", raising=False)
    monkeypatch.delenv("HARNESS_NON_INTERACTIVE", raising=False)
    code = main(
        ["--env-file", str(custom_env), "run", "Say done", "--cwd", str(tmp_path)],
        llm_client=MockLLMClient([LLMResponse(content="Done.", total_tokens=5)]),
    )
    assert code == 0

    # Poison inputs: missing --env-file or invalid HARNESS_MAX_STEPS fail cleanly with exit 1.
    assert main(["--env-file", str(tmp_path / "missing.env"), "run", "x"]) == 1
    monkeypatch.setenv("HARNESS_MAX_STEPS", "not-an-int")
    assert main(["run", "x"]) == 1
