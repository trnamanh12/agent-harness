"""SQLite WAL structural repo map and exact symbol reader keyed by file SHA-256."""

from __future__ import annotations

import os
import posixpath
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import tiktoken

from harness.indexing.ast_parser import ParsedFile, TreeSitterPythonParser, compute_sha256

IGNORED_DIRS = frozenset(
    {
        ".git",
        ".agent",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        "node_modules",
        ".mypy_cache",
        "dist",
        "build",
    }
)

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(^|/)\.env(\.[^/]+)?$"),
    re.compile(r"(^|/)\.ssh(/|$)"),
    re.compile(r"(^|/)id_(rsa|ed25519|ecdsa|dsa)(\.pub)?$"),
    re.compile(r"(^|/)\.aws/credentials$"),
    re.compile(r"(^|/)\.git/config$"),
)


def _is_secret_rel_path(rel_posix: str) -> bool:
    norm = posixpath.normpath(rel_posix)
    return any(pat.search(norm) for pat in _SECRET_PATTERNS)


def _count_tokens(text: str) -> int:
    if not text:
        return 0
    try:
        enc = tiktoken.get_encoding("cl100k_base")
        return len(enc.encode(text, disallowed_special=()))
    except OSError:
        return max(1, len(text) // 4)


@dataclass(frozen=True)
class SyncStats:
    """Counters summarizing an incremental repository sync."""

    parsed_files: int
    skipped_files: int
    removed_files: int


class RepoMapIndex:
    """Maintains a SHA-256-cached SQLite WAL symbol index for a repository."""

    def __init__(
        self,
        db_path: Path | str,
        *,
        root: Path | None = None,
        parser: TreeSitterPythonParser | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.root = (root or self.db_path.parent.parent).resolve()
        self.parser = parser or TreeSitterPythonParser()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    def _init_db(self) -> None:
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._conn.execute("PRAGMA busy_timeout=5000;")
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS indexed_files (
                rel_path TEXT PRIMARY KEY,
                sha256 TEXT NOT NULL,
                line_count INTEGER NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS symbols (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                rel_path TEXT NOT NULL,
                name TEXT NOT NULL,
                qualified_name TEXT NOT NULL,
                kind TEXT NOT NULL,
                signature TEXT NOT NULL,
                start_line INTEGER NOT NULL,
                end_line INTEGER NOT NULL,
                FOREIGN KEY(rel_path) REFERENCES indexed_files(rel_path) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_symbols_rel_path ON symbols(rel_path);
            CREATE INDEX IF NOT EXISTS idx_symbols_name ON symbols(name);
            """
        )
        self._conn.commit()

    def close(self) -> None:
        """Close the SQLite connection."""
        self._conn.close()

    def __enter__(self) -> RepoMapIndex:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _iter_python_files(self, root: Path) -> list[tuple[str, Path]]:
        results: list[tuple[str, Path]] = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
            for fname in sorted(filenames):
                if not fname.endswith(".py"):
                    continue
                full = Path(dirpath) / fname
                rel = full.relative_to(root).as_posix()
                if _is_secret_rel_path(rel):
                    continue
                results.append((rel, full))
        return results

    def _stored_hashes(self) -> dict[str, str]:
        rows = self._conn.execute("SELECT rel_path, sha256 FROM indexed_files").fetchall()
        return {str(r["rel_path"]): str(r["sha256"]) for r in rows}

    def _upsert_parsed_file(self, parsed: ParsedFile) -> None:
        now = datetime.now(UTC).isoformat()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO indexed_files (rel_path, sha256, line_count, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(rel_path) DO UPDATE SET
                    sha256 = excluded.sha256,
                    line_count = excluded.line_count,
                    updated_at = excluded.updated_at
                """,
                (parsed.rel_path, parsed.sha256, parsed.line_count, now),
            )
            self._conn.execute("DELETE FROM symbols WHERE rel_path = ?", (parsed.rel_path,))
            if parsed.symbols:
                self._conn.executemany(
                    """
                    INSERT INTO symbols (
                        rel_path, name, qualified_name, kind, signature, start_line, end_line
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            parsed.rel_path,
                            s.name,
                            s.qualified_name,
                            s.kind,
                            s.signature,
                            s.start_line,
                            s.end_line,
                        )
                        for s in parsed.symbols
                    ],
                )
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise

    def _delete_paths(self, rel_paths: list[str]) -> None:
        if not rel_paths:
            return
        with self._conn:
            self._conn.executemany(
                "DELETE FROM indexed_files WHERE rel_path = ?",
                [(p,) for p in rel_paths],
            )

    def sync_repo(self, root: Path | None = None) -> SyncStats:
        """Incrementally parse modified/new Python files and prune deleted ones."""
        active_root = (root or self.root).resolve()
        stored = self._stored_hashes()
        disk_files = self._iter_python_files(active_root)
        disk_rels = {rel for rel, _ in disk_files}

        removed = sorted(set(stored) - disk_rels)
        self._delete_paths(removed)

        parsed_count = 0
        skipped_count = 0
        for rel, full_path in disk_files:
            raw = full_path.read_bytes()
            sha = compute_sha256(raw)
            if stored.get(rel) == sha:
                skipped_count += 1
                continue
            parsed = self.parser.parse_bytes(rel, raw)
            self._upsert_parsed_file(parsed)
            parsed_count += 1

        return SyncStats(
            parsed_files=parsed_count,
            skipped_files=skipped_count,
            removed_files=len(removed),
        )

    def index_file(self, file_path: Path | str, *, root: Path | None = None) -> bool:
        """Re-parse and re-index a single file if its SHA-256 changed (or prune if deleted)."""
        active_root = (root or self.root).resolve()
        candidate = Path(file_path)
        if not candidate.is_absolute():
            candidate = active_root / candidate
        resolved = candidate.resolve()
        try:
            rel = resolved.relative_to(active_root).as_posix()
        except ValueError:
            return False
        if _is_secret_rel_path(rel) or not rel.endswith(".py"):
            return False

        if not resolved.is_file():
            self._delete_paths([rel])
            return True

        raw = resolved.read_bytes()
        sha = compute_sha256(raw)
        row = self._conn.execute(
            "SELECT sha256 FROM indexed_files WHERE rel_path = ?",
            (rel,),
        ).fetchone()
        if row is not None and str(row["sha256"]) == sha:
            return False

        parsed = self.parser.parse_bytes(rel, raw)
        self._upsert_parsed_file(parsed)
        return True

    def get_file_symbols(self, rel_path: str) -> list[dict[str, object]]:
        """Return indexed symbol rows for rel_path ordered by start_line."""
        rows = self._conn.execute(
            """
            SELECT name, qualified_name, kind, signature, start_line, end_line
            FROM symbols
            WHERE rel_path = ?
            ORDER BY start_line ASC, id ASC
            """,
            (rel_path,),
        ).fetchall()
        return [dict(r) for r in rows]

    def render_repo_map(self, *, max_tokens: int = 1000, root: Path | None = None) -> str:
        """Sync index and render a compact structural map bounded by max_tokens."""
        if max_tokens < 1:
            raise ValueError("max_tokens must be >= 1")
        self.sync_repo(root=root)

        rows = self._conn.execute(
            """
            SELECT f.rel_path, f.line_count, s.kind, s.signature, s.start_line, s.end_line
            FROM indexed_files f
            LEFT JOIN symbols s ON f.rel_path = s.rel_path
            ORDER BY f.rel_path ASC, s.start_line ASC, s.id ASC
            """
        ).fetchall()
        if not rows:
            return "(no indexed Python files)"

        grouped: dict[str, list[str]] = defaultdict(list)
        file_lines: dict[str, int] = {}
        for row in rows:
            rel = str(row["rel_path"])
            file_lines[rel] = int(row["line_count"])
            if row["signature"] is not None:
                indent = "    " if row["kind"] == "method" else "  "
                grouped[rel].append(
                    f"{indent}L{row['start_line']}-{row['end_line']} {row['signature']}"
                )
            elif rel not in grouped:
                grouped[rel] = []

        # Interleave across top-level packages so one large package cannot starve others
        buckets: dict[str, list[str]] = defaultdict(list)
        for rel in sorted(grouped):
            top = rel.split("/", 1)[0] if "/" in rel else ""
            buckets[top].append(rel)

        ordered_files: list[str] = []
        bucket_lists = [buckets[k] for k in sorted(buckets)]
        idx = 0
        while True:
            added = False
            for blist in bucket_lists:
                if idx < len(blist):
                    ordered_files.append(blist[idx])
                    added = True
            if not added:
                break
            idx += 1

        blocks: list[str] = []
        total_tokens = 0
        omitted = 0
        for pos, rel in enumerate(ordered_files):
            header = f"{rel} ({file_lines[rel]} lines):"
            sym_lines = grouped[rel]
            block = "\n".join([header, *sym_lines]) if sym_lines else f"{header} (module)"
            cost = _count_tokens(block + "\n")
            reserve = 12 if pos < len(ordered_files) - 1 else 0
            if blocks and total_tokens + cost + reserve > max_tokens:
                omitted = len(ordered_files) - pos
                break
            if not blocks and cost > max_tokens:
                # Emit truncated header+first lines if even the first block exceeds max_tokens
                blocks.append(header)
                omitted = len(ordered_files) - pos - 1
                break
            blocks.append(block)
            total_tokens += cost

        if omitted > 0:
            blocks.append(f"... [{omitted} more files omitted within max_tokens={max_tokens}]")
        return "\n".join(blocks)

    def read_symbol(
        self,
        file_path: str,
        symbol_name: str,
        *,
        root: Path | None = None,
    ) -> str:
        """Return 1-indexed line-numbered source for a specific function, method, or class."""
        active_root = (root or self.root).resolve()
        candidate = Path(file_path).expanduser()
        if not candidate.is_absolute():
            candidate = active_root / candidate
        target = candidate.resolve()
        if not target.is_file():
            raise FileNotFoundError(f"File not found: {target}")

        rel = target.relative_to(active_root).as_posix()
        if _is_secret_rel_path(rel):
            raise PermissionError(f"Access to protected secret path '{file_path}' is blocked.")

        self.index_file(target, root=active_root)

        matches = self._conn.execute(
            """
            SELECT qualified_name, kind, start_line, end_line
            FROM symbols
            WHERE rel_path = ? AND qualified_name = ?
            ORDER BY start_line ASC
            """,
            (rel, symbol_name),
        ).fetchall()

        if not matches:
            matches = self._conn.execute(
                """
                SELECT qualified_name, kind, start_line, end_line
                FROM symbols
                WHERE rel_path = ? AND name = ?
                ORDER BY start_line ASC
                """,
                (rel, symbol_name),
            ).fetchall()

        if not matches:
            available = self._conn.execute(
                "SELECT qualified_name FROM symbols WHERE rel_path = ? ORDER BY start_line ASC",
                (rel,),
            ).fetchall()
            avail_names = ", ".join(str(r["qualified_name"]) for r in available) or "none"
            raise ValueError(f"Symbol '{symbol_name}' not found in {rel}. Available: {avail_names}")

        if len(matches) > 1:
            choices = ", ".join(str(r["qualified_name"]) for r in matches)
            raise ValueError(
                f"Ambiguous symbol '{symbol_name}' in {rel}; specify qualified name: {choices}"
            )

        match = matches[0]
        start_line = int(match["start_line"])
        end_line = int(match["end_line"])
        lines = target.read_text(encoding="utf-8").splitlines()
        clamped_end = min(len(lines), end_line)
        numbered = [f"{ln}: {lines[ln - 1]}" for ln in range(start_line, clamped_end + 1)]
        return "\n".join(numbered)
