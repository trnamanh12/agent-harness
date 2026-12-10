"""Standalone stdio MCP server exposing atomic file, shell, and git tools."""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import tempfile
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from harness.contracts.runtime import CommandRunner
from harness.indexing.hybrid_search import HybridCodeSearch
from harness.indexing.repo_map import RepoMapIndex
from harness.resilience.process_runner import ProcessGroupRunner
from harness.tools.schemas import (
    EditFileArgs,
    GitOpsArgs,
    ReadFileArgs,
    ReadSymbolArgs,
    RepoMapArgs,
    RunShellArgs,
    SearchCodeArgs,
)


class LocalCommandRunner:
    """Minimal async CommandRunner used before resilience ProcessGroupRunner."""

    async def run(
        self,
        cmd: str,
        *,
        cwd: Path | None = None,
        timeout: float = 30.0,
    ) -> tuple[int, str, str, bool]:
        proc = await asyncio.create_subprocess_shell(
            cmd,
            cwd=str(cwd) if cwd else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            return (
                proc.returncode if proc.returncode is not None else -1,
                stdout_b.decode("utf-8", errors="replace"),
                stderr_b.decode("utf-8", errors="replace"),
                False,
            )
        except TimeoutError:
            proc.kill()
            stdout_b, stderr_b = await proc.communicate()
            return (
                -1,
                stdout_b.decode("utf-8", errors="replace"),
                stderr_b.decode("utf-8", errors="replace"),
                True,
            )


def resolve_workspace_path(raw_path: str, cwd: Path) -> Path:
    """Resolve raw_path against cwd cleanly."""
    candidate = Path(raw_path).expanduser()
    if not candidate.is_absolute():
        candidate = cwd / candidate
    return candidate.resolve()


def atomic_write_text(target: Path, content: str) -> None:
    """Atomically write content to target using a temp file + os.replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp_", suffix=target.suffix)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def do_read_file(args: ReadFileArgs, *, base_cwd: Path) -> str:
    """Read line-numbered file contents within [start_line, end_line]."""
    cwd = Path(args.cwd).resolve() if args.cwd else base_cwd
    target = resolve_workspace_path(args.path, cwd)
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {target}")
    lines = target.read_text(encoding="utf-8").splitlines()
    end = min(len(lines), args.end_line) if args.end_line is not None else len(lines)
    if args.start_line > len(lines) and lines:
        raise ValueError(f"start_line {args.start_line} exceeds file length {len(lines)}")
    numbered = [
        f"{idx}: {lines[idx - 1]}"
        for idx in range(args.start_line, end + 1)
        if 1 <= idx <= len(lines)
    ]
    return "\n".join(numbered)


def do_edit_file(args: EditFileArgs, *, base_cwd: Path) -> str:
    """Patch [start_line, end_line] if and only if it matches expected_text."""
    cwd = Path(args.cwd).resolve() if args.cwd else base_cwd
    target = resolve_workspace_path(args.path, cwd)
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {target}")
    raw = target.read_text(encoding="utf-8")
    had_trailing_nl = raw.endswith("\n")
    lines = raw.splitlines()
    if args.end_line > len(lines):
        raise ValueError(f"end_line {args.end_line} exceeds file length {len(lines)}")

    actual_segment = "\n".join(lines[args.start_line - 1 : args.end_line])
    if actual_segment != args.expected_text:
        raise ValueError(
            f"expected_text mismatch at lines {args.start_line}-{args.end_line}; "
            f"actual was:\n{actual_segment}"
        )

    replacement_lines = args.new_text.splitlines() if args.new_text != "" else []
    updated_lines = [
        *lines[: args.start_line - 1],
        *replacement_lines,
        *lines[args.end_line :],
    ]
    updated_text = "\n".join(updated_lines)
    if had_trailing_nl and updated_text:
        updated_text += "\n"
    atomic_write_text(target, updated_text)
    return f"Updated {target} (lines {args.start_line}-{args.end_line})."


async def do_run_shell(
    args: RunShellArgs, *, base_cwd: Path, runner: CommandRunner
) -> dict[str, object]:
    """Execute a shell command through the injected CommandRunner."""
    cwd = Path(args.cwd).resolve() if args.cwd else base_cwd
    code, stdout, stderr, timed_out = await runner.run(args.command, cwd=cwd, timeout=args.timeout)
    return {
        "exit_code": code,
        "stdout": stdout,
        "stderr": stderr,
        "timed_out": timed_out,
    }


async def do_git_ops(
    args: GitOpsArgs, *, base_cwd: Path, runner: CommandRunner
) -> dict[str, object]:
    """Execute constrained git status/diff/commit via CommandRunner."""
    cwd = Path(args.cwd).resolve() if args.cwd else base_cwd
    if args.operation == "status":
        cmd = "git status --short"
    elif args.operation == "diff":
        cmd = "git diff"
    else:
        assert args.message is not None
        cmd = f"git commit -am {shlex.quote(args.message)}"
    code, stdout, stderr, timed_out = await runner.run(cmd, cwd=cwd, timeout=30.0)
    return {
        "operation": args.operation,
        "exit_code": code,
        "stdout": stdout,
        "stderr": stderr,
        "timed_out": timed_out,
    }


def do_repo_map(args: RepoMapArgs, *, base_cwd: Path) -> str:
    """Return a compact AST symbol map capped at max_tokens."""
    cwd = Path(args.cwd).resolve() if args.cwd else base_cwd
    with RepoMapIndex(cwd / ".agent" / "index.db", root=cwd) as index:
        return index.render_repo_map(max_tokens=args.max_tokens, root=cwd)


def do_read_symbol(args: ReadSymbolArgs, *, base_cwd: Path) -> str:
    """Return 1-indexed source lines for a specific function, method, or class."""
    cwd = Path(args.cwd).resolve() if args.cwd else base_cwd
    with RepoMapIndex(cwd / ".agent" / "index.db", root=cwd) as index:
        return index.read_symbol(args.file_path, args.symbol_name, root=cwd)


async def do_search_code(args: SearchCodeArgs, *, base_cwd: Path) -> str:
    """Run hybrid keyword + vector AST code search and return compact ranked hits."""
    cwd = Path(args.cwd).resolve() if args.cwd else base_cwd
    with HybridCodeSearch(cwd / ".agent" / "index.db", root=cwd) as searcher:
        hits = await searcher.search(args.query, top_k=args.top_k, root=cwd)
    return json.dumps(
        [
            {
                "file_path": h.rel_path,
                "symbol_name": h.qualified_name,
                "kind": h.kind,
                "start_line": h.start_line,
                "end_line": h.end_line,
                "signature": h.signature,
                "score": h.rrf_score,
            }
            for h in hits
        ]
    )


def create_mcp_server(
    *,
    base_cwd: Path | None = None,
    runner: CommandRunner | None = None,
) -> MCPServer:
    """Build and configure the MCPServer instance."""
    resolved_cwd = (base_cwd or Path(os.environ.get("HARNESS_CWD", Path.cwd()))).resolve()
    active_runner: CommandRunner = runner or ProcessGroupRunner()
    server = MCPServer("agent-harness-tools")

    @server.tool()
    def read_file(
        path: str,
        start_line: int = 1,
        end_line: int | None = None,
        cwd: str | None = None,
    ) -> str:
        """Read a bounded 1-indexed inclusive line range [start_line, end_line]."""
        args = ReadFileArgs(path=path, start_line=start_line, end_line=end_line, cwd=cwd)
        return do_read_file(args, base_cwd=resolved_cwd)

    @server.tool()
    def edit_file(
        path: str,
        start_line: int,
        end_line: int,
        expected_text: str,
        new_text: str,
        cwd: str | None = None,
    ) -> str:
        """Patch 1-indexed [start_line, end_line] when raw expected_text matches."""
        args = EditFileArgs(
            path=path,
            start_line=start_line,
            end_line=end_line,
            expected_text=expected_text,
            new_text=new_text,
            cwd=cwd,
        )
        return do_edit_file(args, base_cwd=resolved_cwd)

    @server.tool()
    async def run_shell(
        command: str,
        timeout: float = 30.0,
        cwd: str | None = None,
    ) -> str:
        """Run a shell command (0-300s timeout) returning JSON exit_code, stdout, stderr."""
        args = RunShellArgs(command=command, timeout=timeout, cwd=cwd)
        result = await do_run_shell(args, base_cwd=resolved_cwd, runner=active_runner)
        return json.dumps(result)

    @server.tool()
    async def git_ops(
        operation: str,
        message: str | None = None,
        cwd: str | None = None,
    ) -> str:
        """Run git 'status', 'diff', or 'commit' (commit requires a non-empty message)."""
        args = GitOpsArgs(operation=operation, message=message, cwd=cwd)  # type: ignore[arg-type]
        result = await do_git_ops(args, base_cwd=resolved_cwd, runner=active_runner)
        return json.dumps(result)

    @server.tool()
    def repo_map(
        max_tokens: int = 1000,
        cwd: str | None = None,
    ) -> str:
        """Return a compact AST symbol map of repository files and exact line ranges."""
        args = RepoMapArgs(max_tokens=max_tokens, cwd=cwd)
        return do_repo_map(args, base_cwd=resolved_cwd)

    @server.tool()
    def read_symbol(
        file_path: str,
        symbol_name: str,
        cwd: str | None = None,
    ) -> str:
        """Read a single function, method (Class.method), or class with 1-indexed lines."""
        args = ReadSymbolArgs(file_path=file_path, symbol_name=symbol_name, cwd=cwd)
        return do_read_symbol(args, base_cwd=resolved_cwd)

    @server.tool()
    async def search_code(
        query: str,
        top_k: int = 5,
        cwd: str | None = None,
    ) -> str:
        """Search AST symbols using parallel keyword + vector similarity with RRF."""
        args = SearchCodeArgs(query=query, top_k=top_k, cwd=cwd)
        return await do_search_code(args, base_cwd=resolved_cwd)

    return server


if __name__ == "__main__":
    create_mcp_server().run(transport="stdio")
