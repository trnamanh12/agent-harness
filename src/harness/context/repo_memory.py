"""Persistent .agent/memory.md loader with stale pruning and 1,500-token hard cap."""

from __future__ import annotations

import importlib.util
import re
import shlex
import shutil
from dataclasses import dataclass
from pathlib import Path

DEFAULT_MEMORY_MAX_TOKENS = 1_500

_PATH_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_/:])([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+(?:\.[A-Za-z0-9]+)?|"
    r"[A-Za-z0-9_.-]+\.(?:py|md|json|toml|yaml|yml|sh|ts|js))\b"
)
_BACKTICK_CODE_RE = re.compile(r"`([^`\n]+)`")
_COMMAND_HEADS = {
    "pytest",
    "ruff",
    "uv",
    "python",
    "python3",
    "make",
    "npm",
    "pnpm",
    "yarn",
    "cargo",
    "go",
    "git",
}


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


@dataclass(frozen=True)
class PrunedEntry:
    """Record of a stale or over-budget memory entry removed at startup."""

    entry: str
    reason: str


@dataclass(frozen=True)
class RepoMemoryResult:
    """Validated, token-capped repository memory ready for static system context."""

    content: str
    kept_entries: tuple[str, ...]
    pruned_entries: tuple[PrunedEntry, ...]
    token_count: int


def _is_command_snippet(snippet: str) -> bool:
    try:
        tokens = shlex.split(snippet.strip())
    except ValueError:
        return False
    if not tokens:
        return False
    head = Path(tokens[0]).name
    if head in _COMMAND_HEADS or snippet.strip().startswith("$ "):
        return True
    return len(tokens) >= 2 and tokens[1].startswith("-") and "/" not in head and "." not in head


def _command_exists(snippet: str, cwd: Path) -> bool:
    cleaned = snippet.strip().lstrip("$ ").strip()
    try:
        tokens = shlex.split(cleaned)
    except ValueError:
        return False
    if not tokens:
        return False

    cmd = tokens[0]
    if shutil.which(cmd) is None and not (cwd / cmd).exists():
        return False

    if Path(cmd).name in {"python", "python3"} and len(tokens) >= 3 and tokens[1] == "-m":
        mod = tokens[2].split(".")[0]
        if importlib.util.find_spec(mod) is None and not (cwd / mod).exists():
            return False

    if Path(cmd).name == "uv" and len(tokens) >= 3 and tokens[1] == "run":
        sub = tokens[2]
        if shutil.which(sub) is None and not (cwd / sub).exists():
            return False

    return True


def _validate_entry(line: str, cwd: Path) -> str | None:
    """Return None if entry is valid, or a pruning reason string if stale."""
    for snippet in _BACKTICK_CODE_RE.findall(line):
        if _is_command_snippet(snippet):
            if not _command_exists(snippet, cwd):
                return f"missing_command:{snippet}"
            # Also validate any file/dir paths passed as arguments inside the command
            for tok in shlex.split(snippet.strip()):
                if "/" in tok and not tok.startswith("-") and not tok.startswith("http"):
                    if not (cwd / tok).exists():
                        return f"missing_path:{tok}"

    for match in _PATH_TOKEN_RE.finditer(line):
        candidate = match.group(1)
        if candidate.startswith("http"):
            continue
        if not (cwd / candidate).exists():
            return f"missing_path:{candidate}"

    return None


class RepoMemoryLoader:
    """Loads .agent/memory.md, prunes stale references, and enforces a 1,500-token cap."""

    def __init__(self, *, max_tokens: int = DEFAULT_MEMORY_MAX_TOKENS) -> None:
        if max_tokens < 1:
            raise ValueError("max_tokens must be >= 1")
        self.max_tokens = min(max_tokens, DEFAULT_MEMORY_MAX_TOKENS)

    def load(self, cwd: Path) -> RepoMemoryResult:
        """Load, validate, prune, and token-cap <cwd>/.agent/memory.md."""
        memory_path = cwd / ".agent" / "memory.md"
        if not memory_path.is_file():
            return RepoMemoryResult(
                content="",
                kept_entries=(),
                pruned_entries=(),
                token_count=0,
            )

        raw_lines = memory_path.read_text(encoding="utf-8").splitlines()
        kept: list[str] = []
        pruned: list[PrunedEntry] = []

        header = "# Repository Memory (.agent/memory.md)"
        current_tokens = _estimate_tokens(header)

        for raw in raw_lines:
            stripped = raw.strip()
            if not stripped:
                continue
            if stripped.startswith("#"):
                # Keep section headings only if within budget
                cost = _estimate_tokens(stripped + "\n")
                if current_tokens + cost <= self.max_tokens:
                    kept.append(stripped)
                    current_tokens += cost
                continue

            reason = _validate_entry(stripped, cwd)
            if reason is not None:
                pruned.append(PrunedEntry(entry=stripped, reason=reason))
                continue

            cost = _estimate_tokens(stripped + "\n")
            if current_tokens + cost > self.max_tokens:
                pruned.append(PrunedEntry(entry=stripped, reason="token_cap_exceeded"))
                continue

            kept.append(stripped)
            current_tokens += cost

        if not any(not line.startswith("#") for line in kept):
            return RepoMemoryResult(
                content="",
                kept_entries=(),
                pruned_entries=tuple(pruned),
                token_count=0,
            )

        content = f"{header}\n" + "\n".join(kept)
        return RepoMemoryResult(
            content=content,
            kept_entries=tuple(kept),
            pruned_entries=tuple(pruned),
            token_count=_estimate_tokens(content),
        )
