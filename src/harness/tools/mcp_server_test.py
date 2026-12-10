"""Unit tests for MCP server tool operations."""

from pathlib import Path

import pytest

from harness.tools.mcp_server import (
    LocalCommandRunner,
    do_edit_file,
    do_git_ops,
    do_read_file,
    do_read_symbol,
    do_repo_map,
    do_run_shell,
    do_search_code,
)
from harness.tools.schemas import (
    EditFileArgs,
    GitOpsArgs,
    ReadFileArgs,
    ReadSymbolArgs,
    RepoMapArgs,
    RunShellArgs,
    SearchCodeArgs,
)


def test_read_and_edit_file_round_trip(tmp_path: Path) -> None:
    target = tmp_path / "sample.py"
    target.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")

    read_out = do_read_file(
        ReadFileArgs(path="sample.py", start_line=1, end_line=2), base_cwd=tmp_path
    )
    assert "1: def add(a, b):" in read_out
    assert "2:     return a - b" in read_out

    msg = do_edit_file(
        EditFileArgs(
            path="sample.py",
            start_line=2,
            end_line=2,
            expected_text="    return a - b",
            new_text="    return a + b",
        ),
        base_cwd=tmp_path,
    )
    assert "Updated" in msg
    assert target.read_text(encoding="utf-8") == "def add(a, b):\n    return a + b\n"


def test_edit_file_rejects_expected_text_mismatch(tmp_path: Path) -> None:
    target = tmp_path / "sample.py"
    target.write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="mismatch"):
        do_edit_file(
            EditFileArgs(
                path="sample.py",
                start_line=1,
                end_line=1,
                expected_text="x = 2",
                new_text="x = 3",
            ),
            base_cwd=tmp_path,
        )
    assert target.read_text(encoding="utf-8") == "x = 1\n"


async def test_run_shell_and_git_ops_validation(tmp_path: Path) -> None:
    runner = LocalCommandRunner()
    res = await do_run_shell(RunShellArgs(command="echo hello"), base_cwd=tmp_path, runner=runner)
    assert res["exit_code"] == 0
    assert "hello" in str(res["stdout"])

    with pytest.raises(ValueError, match="commit"):
        GitOpsArgs(operation="commit", message="   ")

    git_res = await do_git_ops(GitOpsArgs(operation="status"), base_cwd=tmp_path, runner=runner)
    assert git_res["operation"] == "status"


def test_do_repo_map_and_do_read_symbol(tmp_path: Path) -> None:
    (tmp_path / "svc.py").write_text(
        "def compute(x: int) -> int:\n    return x + 1\n",
        encoding="utf-8",
    )
    rmap = do_repo_map(RepoMapArgs(max_tokens=200), base_cwd=tmp_path)
    assert "svc.py" in rmap
    assert "def compute(x: int) -> int" in rmap

    sym = do_read_symbol(
        ReadSymbolArgs(file_path="svc.py", symbol_name="compute"),
        base_cwd=tmp_path,
    )
    assert sym == "1: def compute(x: int) -> int:\n2:     return x + 1"


async def test_do_search_code_returns_ranked_hits(tmp_path: Path) -> None:
    (tmp_path / "svc.py").write_text(
        "def compute_invoice_total(qty: int, price: int) -> int:\n    return qty * price\n",
        encoding="utf-8",
    )
    raw = await do_search_code(SearchCodeArgs(query="invoice total", top_k=3), base_cwd=tmp_path)
    assert "compute_invoice_total" in raw
    assert "svc.py" in raw
