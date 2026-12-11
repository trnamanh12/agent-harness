"""Unit tests for MCP server tool operations."""

import json
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from harness.tools.mcp_server import (
    LocalCommandRunner,
    do_edit_file,
    do_fetch_url,
    do_git_ops,
    do_read_file,
    do_read_symbol,
    do_repo_map,
    do_run_shell,
    do_search_code,
    do_web_search,
    do_write_file,
)
from harness.tools.schemas import (
    EditFileArgs,
    FetchUrlArgs,
    GitOpsArgs,
    ReadFileArgs,
    ReadSymbolArgs,
    RepoMapArgs,
    RunShellArgs,
    SearchCodeArgs,
    WebSearchArgs,
    WriteFileArgs,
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


def test_do_write_file_creates_and_overwrites_atomically(tmp_path: Path) -> None:
    msg = do_write_file(
        WriteFileArgs(path="reports/summary.md", content="# Topic Report\n\nDetails.\n"),
        base_cwd=tmp_path,
    )
    assert "Wrote" in msg
    target = tmp_path / "reports" / "summary.md"
    assert target.read_text(encoding="utf-8") == "# Topic Report\n\nDetails.\n"


async def test_do_web_search_validates_and_returns_structured_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValidationError):
        WebSearchArgs(query="   ")

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        await do_web_search(WebSearchArgs(query="python 3.13 features"))

    async def fake_search(query: str, max_results: int) -> dict[str, object]:
        return {
            "query": query,
            "search_queries": [query],
            "summary": "Summary text",
            "sources": [{"title": "Docs", "url": "https://docs.python.org"}][:max_results],
        }

    out = await do_web_search(WebSearchArgs(query="python", max_results=3), searcher=fake_search)
    parsed = json.loads(out)
    assert parsed["summary"] == "Summary text"
    assert parsed["sources"][0]["url"] == "https://docs.python.org"


async def test_do_fetch_url_strips_html_and_blocks_ssrf() -> None:
    with pytest.raises(ValidationError):
        FetchUrlArgs(url="file:///etc/passwd")

    def public_resolver(host: str, port: int) -> list[str]:
        return ["93.184.216.34"]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "redirect.example.com":
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest"})
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text="<html><head><script>bad()</script></head><body><h1>Hello</h1><p>World</p></body></html>",
        )

    transport = httpx.MockTransport(handler)
    raw = await do_fetch_url(
        FetchUrlArgs(url="https://example.com/article", max_chars=500),
        transport=transport,
        resolver=public_resolver,
    )
    data = json.loads(raw)
    assert data["status_code"] == 200
    assert "Hello World" in data["text"]
    assert "bad()" not in data["text"]

    # Direct localhost, metadata IP, DNS-rebinding private IP, and redirect SSRF must be blocked.
    for blocked in (
        "http://localhost:8080/admin",
        "http://127.0.0.1/secret",
        "http://169.254.169.254/latest/meta-data",
    ):
        with pytest.raises(ValueError, match="Blocked"):
            await do_fetch_url(FetchUrlArgs(url=blocked), transport=transport)

    with pytest.raises(ValueError, match="Blocked SSRF target IP"):
        await do_fetch_url(
            FetchUrlArgs(url="https://rebind.example.com/"),
            transport=transport,
            resolver=lambda _h, _p: ["10.0.0.1"],
        )

    with pytest.raises(ValueError, match="Blocked"):
        await do_fetch_url(
            FetchUrlArgs(url="https://redirect.example.com/"),
            transport=transport,
            resolver=public_resolver,
        )
