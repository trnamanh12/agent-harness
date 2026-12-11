"""Standalone stdio MCP server exposing atomic file, shell, and git tools."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import shlex
import socket
import tempfile
from collections.abc import Awaitable, Callable
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx
from google import genai
from google.genai import types
from mcp.server.mcpserver import MCPServer

from harness.contracts.runtime import CommandRunner
from harness.indexing.hybrid_search import HybridCodeSearch
from harness.indexing.repo_map import RepoMapIndex
from harness.resilience.process_runner import ProcessGroupRunner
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


_MAX_FETCH_BYTES = 512_000
_MAX_FETCH_REDIRECTS = 3
_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal")
_BLOCKED_HOSTNAMES = frozenset({"localhost", "metadata.google.internal"})

WebSearchBackend = Callable[[str, int], Awaitable[dict[str, object]]]
HostResolver = Callable[[str, int], list[str]]


class _TextExtractor(HTMLParser):
    """Minimal HTML-to-text extractor skipping script/style blocks."""

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in {"script", "style", "noscript"}:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style", "noscript"} and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data.strip():
            self._parts.append(data.strip())

    def get_text(self) -> str:
        return re.sub(r"\s+", " ", " ".join(self._parts)).strip()


def _is_public_ip(raw_ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(raw_ip.split("%", 1)[0])
    except ValueError:
        return False
    return (
        addr.is_global
        and not addr.is_private
        and not addr.is_loopback
        and not addr.is_link_local
        and not addr.is_multicast
        and not addr.is_reserved
        and not addr.is_unspecified
    )


def _default_host_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos if info[4]]


def _validate_public_url(url: str, *, resolver: HostResolver | None = None) -> str:
    """Validate http/https URL and block localhost, private, link-local, and metadata IPs."""
    parsed = urlparse(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"Blocked URL '{url}': only http/https with valid hostname allowed.")

    host = parsed.hostname.lower().rstrip(".")
    if host in _BLOCKED_HOSTNAMES or any(host.endswith(s) for s in _BLOCKED_HOST_SUFFIXES):
        raise ValueError(f"Blocked SSRF target hostname: '{host}'.")

    is_ip_literal = True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        is_ip_literal = False

    if is_ip_literal:
        if not _is_public_ip(host):
            raise ValueError(f"Blocked non-public IP address '{host}'.")
    else:
        port = parsed.port or (443 if scheme == "https" else 80)
        resolve_fn = resolver or _default_host_resolver
        try:
            ips = resolve_fn(host, port)
        except OSError as exc:
            raise ValueError(f"Could not resolve hostname '{host}': {exc}") from exc
        if not ips:
            raise ValueError(f"Hostname '{host}' resolved to no IP addresses.")
        for ip in ips:
            if not _is_public_ip(ip):
                raise ValueError(f"Blocked SSRF target IP '{ip}' for host '{host}'.")

    return url.strip()


def do_write_file(args: WriteFileArgs, *, base_cwd: Path) -> str:
    """Atomically create or overwrite a workspace file."""
    cwd = Path(args.cwd).resolve() if args.cwd else base_cwd
    target = resolve_workspace_path(args.path, cwd)
    atomic_write_text(target, args.content)
    return f"Wrote {target} ({len(args.content)} chars)."


async def _gemini_google_search(query: str, max_results: int) -> dict[str, object]:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY environment variable is required for web_search.")

    env_model = (
        os.environ.get("HARNESS_SEARCH_MODEL", "").strip()
        or os.environ.get("HARNESS_MODEL", "").strip()
    )
    model = env_model if env_model.lower().startswith("gemini") else "gemini-2.5-flash"

    client = genai.Client(api_key=api_key)
    response = await client.aio.models.generate_content(
        model=model,
        contents=query,
        config=types.GenerateContentConfig(
            tools=[types.Tool(google_search=types.GoogleSearch())],
        ),
    )
    candidates = getattr(response, "candidates", None) or []
    candidate = candidates[0] if candidates else None
    content_obj = getattr(candidate, "content", None)
    parts = getattr(content_obj, "parts", None) or []
    summary = "".join(
        str(getattr(p, "text", ""))
        for p in parts
        if getattr(p, "text", None) and not getattr(p, "thought", False)
    ).strip()

    grounding = getattr(candidate, "grounding_metadata", None)
    queries = list(getattr(grounding, "web_search_queries", None) or [])
    sources: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for chunk in getattr(grounding, "grounding_chunks", None) or []:
        web = getattr(chunk, "web", None)
        uri = str(getattr(web, "uri", None) or "").strip()
        title = str(getattr(web, "title", None) or "").strip()
        if uri and uri not in seen_urls:
            seen_urls.add(uri)
            sources.append({"title": title, "url": uri})
        if len(sources) >= max_results:
            break

    return {
        "query": query,
        "search_queries": queries,
        "summary": summary[:4000],
        "sources": sources,
    }


async def do_web_search(
    args: WebSearchArgs,
    *,
    searcher: WebSearchBackend | None = None,
) -> str:
    """Run Gemini Google Search grounding and return bounded structured JSON."""
    backend = searcher or _gemini_google_search
    payload = await backend(args.query.strip(), args.max_results)
    return json.dumps(payload)


async def do_fetch_url(
    args: FetchUrlArgs,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    resolver: HostResolver | None = None,
) -> str:
    """Fetch a public http/https URL with SSRF checks on initial and redirect hops."""
    current_url = _validate_public_url(args.url, resolver=resolver)
    async with httpx.AsyncClient(
        timeout=args.timeout,
        follow_redirects=False,
        transport=transport,
    ) as client:
        response: httpx.Response | None = None
        for _ in range(_MAX_FETCH_REDIRECTS + 1):
            response = await client.get(
                current_url,
                headers={"User-Agent": "agent-harness/0.1 (research)"},
            )
            if response.is_redirect:
                location = response.headers.get("location", "")
                if not location:
                    raise ValueError("Redirect response missing Location header.")
                next_url = urljoin(current_url, location)
                current_url = _validate_public_url(next_url, resolver=resolver)
                continue
            break
        else:
            raise ValueError(f"Exceeded max redirects ({_MAX_FETCH_REDIRECTS}).")

        assert response is not None
        response.raise_for_status()
        raw_bytes = response.content[:_MAX_FETCH_BYTES]
        encoding = response.encoding or "utf-8"
        decoded = raw_bytes.decode(encoding, errors="replace")

    content_type = str(response.headers.get("content-type", "")).lower()
    if "html" in content_type or "<html" in decoded[:512].lower():
        extractor = _TextExtractor()
        extractor.feed(decoded)
        extractor.close()
        text = extractor.get_text()
    else:
        text = decoded.strip()

    truncated = len(text) > args.max_chars or len(response.content) > _MAX_FETCH_BYTES
    return json.dumps(
        {
            "url": current_url,
            "status_code": response.status_code,
            "content_type": content_type,
            "truncated": truncated,
            "text": text[: args.max_chars],
        }
    )


def create_mcp_server(
    *,
    base_cwd: Path | None = None,
    runner: CommandRunner | None = None,
    web_searcher: WebSearchBackend | None = None,
    fetch_transport: httpx.AsyncBaseTransport | None = None,
    host_resolver: HostResolver | None = None,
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

    @server.tool()
    def write_file(
        path: str,
        content: str,
        cwd: str | None = None,
    ) -> str:
        """Atomically create or overwrite a workspace file."""
        args = WriteFileArgs(path=path, content=content, cwd=cwd)
        return do_write_file(args, base_cwd=resolved_cwd)

    @server.tool()
    async def web_search(
        query: str,
        max_results: int = 5,
        cwd: str | None = None,
    ) -> str:
        """Search the web using Gemini Google Search grounding and return cited sources."""
        args = WebSearchArgs(query=query, max_results=max_results, cwd=cwd)
        return await do_web_search(args, searcher=web_searcher)

    @server.tool()
    async def fetch_url(
        url: str,
        max_chars: int = 8000,
        timeout: float = 15.0,
        cwd: str | None = None,
    ) -> str:
        """Fetch and extract readable text from a public http/https URL (SSRF-guarded)."""
        args = FetchUrlArgs(url=url, max_chars=max_chars, timeout=timeout, cwd=cwd)
        return await do_fetch_url(
            args,
            transport=fetch_transport,
            resolver=host_resolver,
        )

    return server


if __name__ == "__main__":
    create_mcp_server().run(transport="stdio")
