"""Unit tests for CLI parser and report command."""

from pathlib import Path

from harness.cli.main import build_parser, main


def test_cli_parser_and_missing_report_returns_1(tmp_path: Path) -> None:
    parser = build_parser()
    parsed = parser.parse_args(["run", "Fix tests", "--non-interactive", "--max-steps", "5"])
    assert parsed.goal == "Fix tests"
    assert parsed.non_interactive is True
    assert parsed.max_steps == 5

    exit_code = main(["report", "--log", str(tmp_path / "missing.jsonl")])
    assert exit_code == 1


def test_cli_parser_supports_resume_without_positional_goal() -> None:
    parser = build_parser()
    parsed = parser.parse_args(["run", "--resume", "abc123", "--non-interactive"])
    assert parsed.resume_session_id == "abc123"
    assert parsed.goal is None
    assert parsed.non_interactive is True
