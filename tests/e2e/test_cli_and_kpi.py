"""End-to-end tests for headless CLI exit codes, allowlist enforcement, and KPI report."""

import sys
from pathlib import Path

from harness.cli.main import main
from harness.core.openai_client import MockLLMClient
from harness.core.schemas import LLMResponse, ToolCall


def test_e2e_cli_headless_fix_exit_0_and_kpi_report(tmp_path: Path, capsys: object) -> None:
    (tmp_path / "calc.py").write_text("def mul(a, b):\n    return a + b\n", encoding="utf-8")
    (tmp_path / "test_calc.py").write_text(
        "from calc import mul\n\ndef test_mul():\n    assert mul(3, 4) == 12\n",
        encoding="utf-8",
    )
    log_path = tmp_path / "logs" / "run.jsonl"

    llm = MockLLMClient(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="search_tools",
                        arguments={"query": ""},
                    )
                ],
                total_tokens=15,
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="c2",
                        name="edit_file",
                        arguments={
                            "path": "calc.py",
                            "start_line": 2,
                            "end_line": 2,
                            "expected_text": "    return a + b",
                            "new_text": "    return a * b",
                        },
                    )
                ],
                total_tokens=20,
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="c3",
                        name="run_shell",
                        arguments={"command": f"{sys.executable} -m pytest -q"},
                    )
                ],
                total_tokens=20,
            ),
            LLMResponse(content="Fixed mul() and verified tests.", total_tokens=10),
        ]
    )

    code = main(
        [
            "run",
            "Fix failing test in test_calc.py",
            "--non-interactive",
            "--cwd",
            str(tmp_path),
            "--log",
            str(log_path),
        ],
        llm_client=llm,
    )
    assert code == 0
    assert "return a * b" in (tmp_path / "calc.py").read_text(encoding="utf-8")

    rep_code = main(["report", "--log", str(log_path)])
    assert rep_code == 0
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    assert "Task Success Rate : 100.0%" in captured.out
    assert "Tool Success Rate : 100.0%" in captured.out


def test_e2e_cli_headless_exits_1_on_budget_exhaustion(tmp_path: Path) -> None:
    log_path = tmp_path / "logs" / "run.jsonl"
    llm = MockLLMClient(
        [
            LLMResponse(
                tool_calls=[ToolCall(id="c1", name="search_tools", arguments={"query": "read"})],
                total_tokens=10,
            )
            for _ in range(5)
        ]
    )
    code = main(
        [
            "run",
            "Loop until budget exhausted",
            "--non-interactive",
            "--max-steps",
            "2",
            "--cwd",
            str(tmp_path),
            "--log",
            str(log_path),
            "--session-id",
            "sess-budget",
        ],
        llm_client=llm,
    )
    assert code == 1
    transcript_file = tmp_path / "logs" / "transcripts" / "sess-budget.md"
    assert transcript_file.is_file()
    content = transcript_file.read_text(encoding="utf-8")
    assert "`max_steps_exceeded`" in content
    assert "### Step 1" in content
    assert "### Step 2" in content


def test_e2e_transcript_auto_export_on_error_resume_and_cli_rerender(
    tmp_path: Path,
    capsys: object,
) -> None:
    log_path = tmp_path / "logs" / "run.jsonl"

    class _FailingAfterStep1LLM:
        def __init__(self) -> None:
            self.calls = 0

        async def chat(self, messages: list[dict[str, object]], tools=None) -> LLMResponse:
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(
                    content="Step 1 search",
                    tool_calls=[
                        ToolCall(id="c1", name="search_tools", arguments={"query": "read"})
                    ],
                    total_tokens=12,
                )
            raise RuntimeError("boom-llm-error")

    err_code = main(
        [
            "run",
            "Recoverable task",
            "--non-interactive",
            "--cwd",
            str(tmp_path),
            "--log",
            str(log_path),
            "--session-id",
            "sess-resume-tr",
        ],
        llm_client=_FailingAfterStep1LLM(),
    )
    assert err_code == 1
    tr_path = tmp_path / "logs" / "transcripts" / "sess-resume-tr.md"
    assert tr_path.is_file()
    err_md = tr_path.read_text(encoding="utf-8")
    assert "`error`" in err_md
    assert "boom-llm-error" in err_md
    assert "### Step 1" in err_md

    # Resume and complete; transcript should include Step 1 + Step 2 and final_message.
    resumed_llm = MockLLMClient([LLMResponse(content="Recovered and finished.", total_tokens=8)])
    ok_code = main(
        [
            "run",
            "--resume",
            "sess-resume-tr",
            "--non-interactive",
            "--cwd",
            str(tmp_path),
            "--log",
            str(log_path),
        ],
        llm_client=resumed_llm,
    )
    assert ok_code == 0
    resumed_md = tr_path.read_text(encoding="utf-8")
    assert "`completed`" in resumed_md
    assert "### Step 1" in resumed_md
    assert "### Step 2" in resumed_md
    assert "Recovered and finished." in resumed_md

    # Re-render via CLI from SessionStore checkpoints.
    rerender_out = tmp_path / "custom_rerender.md"
    cli_code = main(
        [
            "transcript",
            "--session-id",
            "sess-resume-tr",
            "--cwd",
            str(tmp_path),
            "--out",
            str(rerender_out),
        ]
    )
    assert cli_code == 0
    assert rerender_out.read_text(encoding="utf-8") == resumed_md

    # Re-render via CLI from JSONL Event History to stdout.
    jsonl_code = main(["transcript", "--log", str(log_path), "--stdout"])
    assert jsonl_code == 0
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    assert "Recovered and finished." in captured.out
    assert "`completed`" in captured.out


def test_e2e_no_auto_transcript_flag_disables_export(tmp_path: Path) -> None:
    log_path = tmp_path / "logs" / "run.jsonl"
    llm = MockLLMClient([LLMResponse(content="Done.", total_tokens=5)])
    code = main(
        [
            "run",
            "Simple goal",
            "--non-interactive",
            "--no-auto-transcript",
            "--cwd",
            str(tmp_path),
            "--log",
            str(log_path),
            "--session-id",
            "sess-disabled",
        ],
        llm_client=llm,
    )
    assert code == 0
    assert not (tmp_path / "logs" / "transcripts" / "sess-disabled.md").exists()
