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
        ],
        llm_client=llm,
    )
    assert code == 1
