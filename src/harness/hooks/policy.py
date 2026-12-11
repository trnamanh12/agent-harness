"""Pure domain security policy evaluator (zero I/O)."""

from __future__ import annotations

import ipaddress
import os
import posixpath
import re
import shlex
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel

DEFAULT_ALLOWLIST: tuple[str, ...] = (
    "pytest",
    "ruff",
    "python",
    "python3",
    "uv",
    "git status",
    "git diff",
    "echo",
)

DANGEROUS_COMMAND_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("rm -rf", re.compile(r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f|\brm\s+-[a-zA-Z]*f[a-zA-Z]*r")),
    ("sudo", re.compile(r"(^|\s|;|&|\|)sudo(\s|$)")),
    ("mkfs", re.compile(r"(^|\s|;|&|\|)mkfs(\.[a-z0-9]+)?(\s|$)")),
    ("dd if=", re.compile(r"\bdd\s+if=")),
    ("fork bomb", re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;")),
    ("chmod 777 /", re.compile(r"\bchmod\s+-R\s+777\s+/")),
)

SECRET_PATH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(^|/)\.env(\.[^/]+)?$"),
    re.compile(r"(^|/)\.ssh(/|$)"),
    re.compile(r"(^|/)id_(rsa|ed25519|ecdsa|dsa)(\.pub)?$"),
    re.compile(r"(^|/)\.aws/credentials$"),
    re.compile(r"(^|/)\.git/config$"),
)

_BLOCKED_SSRF_HOSTS: frozenset[str] = frozenset({"localhost", "metadata.google.internal"})
_BLOCKED_SSRF_SUFFIXES: tuple[str, ...] = (".localhost", ".local", ".internal")

SHELL_SPLIT_RE = re.compile(r"\s*(?:&&|\|\||;|\|)\s*")


class PolicyDecision(BaseModel):
    """Outcome of a security policy evaluation."""

    action: Literal["allow", "ask", "deny"]
    reason: str = ""


def _normalize_path_str(raw: str, cwd: Path | None = None) -> str:
    expanded = os.path.expanduser(raw.strip())
    if cwd is not None and not os.path.isabs(expanded):
        joined = posixpath.join(cwd.as_posix(), expanded)
        return posixpath.normpath(joined)
    return posixpath.normpath(expanded)


def is_secret_path(raw: str, cwd: Path | None = None) -> bool:
    """Return True if raw or its normalized path targets a protected secret."""
    candidates = {raw.strip(), os.path.expanduser(raw.strip()), _normalize_path_str(raw, cwd)}
    for cand in candidates:
        posix_cand = cand.replace("\\", "/")
        if any(pat.search(posix_cand) for pat in SECRET_PATH_PATTERNS):
            return True
    return False


def is_ssrf_target_url(raw_url: str) -> bool:
    """Return True if raw_url uses a non-http(s) scheme or targets a local/private host."""
    parsed = urlparse(raw_url.strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return True
    host = parsed.hostname.lower().rstrip(".")
    if host in _BLOCKED_SSRF_HOSTS or any(host.endswith(s) for s in _BLOCKED_SSRF_SUFFIXES):
        return True
    try:
        addr = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    return not (
        addr.is_global
        and not addr.is_private
        and not addr.is_loopback
        and not addr.is_link_local
        and not addr.is_multicast
        and not addr.is_reserved
        and not addr.is_unspecified
    )


def _shell_references_secret(command: str, cwd: Path | None = None) -> bool:
    try:
        tokens = shlex.split(command)
    except ValueError:
        tokens = command.split()
    for token in tokens:
        if is_secret_path(token, cwd=cwd):
            return True
    return False


def _matches_allowlist(command: str, allowlist: tuple[str, ...]) -> bool:
    if "`" in command or "$(" in command:
        return False
    segments = [seg.strip() for seg in SHELL_SPLIT_RE.split(command) if seg.strip()]
    if not segments:
        return False
    for seg in segments:
        try:
            tokens = shlex.split(seg)
        except ValueError:
            return False
        if not tokens:
            return False
        allowed_seg = False
        for prefix in allowlist:
            prefix_tokens = prefix.split()
            if len(tokens) >= len(prefix_tokens) and tokens[: len(prefix_tokens)] == prefix_tokens:
                allowed_seg = True
                break
            # Allow `python -m pytest` or `/path/to/python -m pytest` when python/pytest allowed
            if Path(tokens[0]).name == prefix_tokens[0] and len(prefix_tokens) == 1:
                allowed_seg = True
                break
        if not allowed_seg:
            return False
    return True


class SecurityPolicy:
    """Enforces path, command, and interactive/headless permission rules."""

    def __init__(
        self,
        *,
        non_interactive: bool = False,
        command_allowlist: tuple[str, ...] = DEFAULT_ALLOWLIST,
    ) -> None:
        self.non_interactive = non_interactive
        self.command_allowlist = command_allowlist

    def evaluate(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        cwd: Path | None = None,
    ) -> PolicyDecision:
        """Evaluate whether a tool call should be allowed, asked, or denied."""
        if tool_name in {"read_file", "edit_file", "write_file", "rewrite_function", "read_symbol"}:
            raw_path = str(arguments.get("path") or arguments.get("file_path") or "")
            if raw_path and is_secret_path(raw_path, cwd=cwd):
                return PolicyDecision(
                    action="deny",
                    reason=f"Access to protected secret path '{raw_path}' is blocked.",
                )
            if tool_name in {"read_file", "read_symbol"}:
                return PolicyDecision(action="allow")
            return PolicyDecision(
                action="allow" if self.non_interactive else "ask",
                reason=f"{tool_name} modifies workspace files.",
            )

        if tool_name in {"repo_map", "search_code"}:
            return PolicyDecision(action="allow")

        if tool_name == "web_search":
            query = str(arguments.get("query") or "")
            if not query.strip():
                return PolicyDecision(action="deny", reason="web_search query must be non-empty.")
            return PolicyDecision(action="allow")

        if tool_name == "fetch_url":
            raw_url = str(arguments.get("url") or "")
            if not raw_url.strip() or is_ssrf_target_url(raw_url):
                return PolicyDecision(
                    action="deny",
                    reason=f"Blocked SSRF or invalid URL '{raw_url}'.",
                )
            return PolicyDecision(action="allow")

        if tool_name == "run_shell":
            cmd = str(arguments.get("command") or "")
            for label, pattern in DANGEROUS_COMMAND_PATTERNS:
                if pattern.search(cmd):
                    return PolicyDecision(
                        action="deny",
                        reason=f"Dangerous shell command blocked ({label}).",
                    )
            if _shell_references_secret(cmd, cwd=cwd):
                return PolicyDecision(
                    action="deny",
                    reason="Shell command references a protected secret path.",
                )
            if self.non_interactive:
                if not _matches_allowlist(cmd, self.command_allowlist):
                    return PolicyDecision(
                        action="deny",
                        reason=f"Command '{cmd}' is not in the non-interactive allowlist.",
                    )
                return PolicyDecision(action="allow")
            return PolicyDecision(action="ask", reason=f"Execute shell command: {cmd}")

        if tool_name == "git_ops":
            op = str(arguments.get("operation") or "")
            if op in {"status", "diff"}:
                return PolicyDecision(action="allow")
            if op == "commit":
                return PolicyDecision(
                    action="allow" if self.non_interactive else "ask",
                    reason="git commit creates a repository commit.",
                )
            return PolicyDecision(action="deny", reason=f"Unsupported git_ops operation: {op}")

        if tool_name == "search_tools":
            return PolicyDecision(action="allow")

        return PolicyDecision(
            action="allow" if self.non_interactive else "ask",
            reason=f"Invoke tool '{tool_name}'.",
        )
