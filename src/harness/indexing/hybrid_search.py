"""Hybrid AST code search: sqlite-vec vector similarity + ripgrep/BM25 + RRF."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import shutil
import sqlite3
import struct
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

import sqlite_vec

from harness.indexing.ast_parser import TreeSitterPythonParser, compute_sha256
from harness.indexing.repo_map import IGNORED_DIRS, RepoMapIndex, _is_secret_rel_path

DEFAULT_EMBED_DIM = 256
RRF_K = 60

_CAMEL_SPLIT_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@runtime_checkable
class Embedder(Protocol):
    """Produces fixed-dimension dense float vectors for code chunks and queries."""

    dim: int

    def embed(self, text: str) -> list[float]:
        """Return an L2-normalized embedding vector of length self.dim."""
        ...


class LocalHashEmbedder:
    """Deterministic offline feature-hashing embedder over code identifiers and trigrams."""

    def __init__(self, dim: int = DEFAULT_EMBED_DIM) -> None:
        if dim < 16:
            raise ValueError("dim must be >= 16")
        self.dim = dim

    def embed(self, text: str) -> list[float]:
        """Embed text into a deterministic L2-normalized vector."""
        vec = [0.0] * self.dim
        features = _extract_features(text)
        if not features:
            return vec
        for feat, weight in features.items():
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            raw = int.from_bytes(digest, "little")
            bucket = raw % self.dim
            sign = 1.0 if ((raw >> 63) & 1) == 0 else -1.0
            vec[bucket] += sign * weight
        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0.0:
            vec = [v / norm for v in vec]
        return vec


def _extract_features(text: str) -> dict[str, float]:
    counts: dict[str, float] = defaultdict(float)
    for ident in _TOKEN_RE.findall(text):
        lower = ident.lower()
        counts[f"id:{lower}"] += 2.0
        for part in _CAMEL_SPLIT_RE.sub("_", ident).split("_"):
            p = part.lower()
            if len(p) >= 2:
                counts[f"sub:{p}"] += 1.5
        if len(lower) >= 3:
            for i in range(len(lower) - 2):
                counts[f"tri:{lower[i : i + 3]}"] += 0.5
    return counts


def serialize_float32(vec: list[float]) -> bytes:
    """Pack a float list into little-endian float32 bytes for sqlite-vec."""
    return struct.pack(f"<{len(vec)}f", *vec)


@dataclass(frozen=True)
class SearchHit:
    """Single ranked code search result from hybrid RRF retrieval."""

    rel_path: str
    symbol_name: str
    qualified_name: str
    kind: str
    signature: str
    start_line: int
    end_line: int
    rrf_score: float
    snippet: str


def reciprocal_rank_fusion(
    ranked_lists: list[list[int]],
    *,
    k: int = RRF_K,
) -> list[tuple[int, float]]:
    """Merge multiple ranked chunk-ID lists via Reciprocal Rank Fusion."""
    scores: dict[int, float] = defaultdict(float)
    for ranked in ranked_lists:
        for rank_idx, chunk_id in enumerate(ranked, start=1):
            scores[chunk_id] += 1.0 / (k + rank_idx)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


class HybridCodeSearch:
    """Combines sqlite-vec vector similarity and ripgrep/FTS5 keyword search via RRF."""

    def __init__(
        self,
        db_path: Path | str,
        *,
        root: Path | None = None,
        embedder: Embedder | None = None,
        parser: TreeSitterPythonParser | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.root = (root or self.db_path.parent.parent).resolve()
        self.embedder: Embedder = embedder or LocalHashEmbedder()
        self.parser = parser or TreeSitterPythonParser()
        self._repo_map = RepoMapIndex(self.db_path, root=self.root, parser=self.parser)
        self._conn = self._open_vec_connection()
        self._init_tables()

    def _open_vec_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.enable_load_extension(True)
        try:
            sqlite_vec.load(conn)
        finally:
            conn.enable_load_extension(False)
        return conn

    def _init_tables(self) -> None:
        dim = self.embedder.dim
        self._conn.executescript(
            f"""
            CREATE TABLE IF NOT EXISTS code_chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                rel_path TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                symbol_name TEXT NOT NULL,
                qualified_name TEXT NOT NULL,
                kind TEXT NOT NULL,
                signature TEXT NOT NULL,
                start_line INTEGER NOT NULL,
                end_line INTEGER NOT NULL,
                content TEXT NOT NULL,
                FOREIGN KEY(rel_path) REFERENCES indexed_files(rel_path) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_code_chunks_rel_path ON code_chunks(rel_path);

            CREATE VIRTUAL TABLE IF NOT EXISTS vec_chunks USING vec0(
                chunk_id INTEGER PRIMARY KEY,
                embedding float[{dim}]
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                chunk_id UNINDEXED,
                rel_path,
                qualified_name,
                signature,
                content
            );
            """
        )
        self._conn.commit()

    def close(self) -> None:
        """Close SQLite connections."""
        self._conn.close()
        self._repo_map.close()

    def __enter__(self) -> HybridCodeSearch:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _delete_file_chunks(self, rel_path: str) -> None:
        rows = self._conn.execute(
            "SELECT id FROM code_chunks WHERE rel_path = ?",
            (rel_path,),
        ).fetchall()
        chunk_ids = [int(r["id"]) for r in rows]
        for cid in chunk_ids:
            self._conn.execute("DELETE FROM vec_chunks WHERE chunk_id = ?", (cid,))
            self._conn.execute("DELETE FROM chunks_fts WHERE chunk_id = ?", (str(cid),))
        self._conn.execute("DELETE FROM code_chunks WHERE rel_path = ?", (rel_path,))

    def _embed_parsed_file(self, rel_path: str, raw: bytes) -> None:
        parsed = self.parser.parse_bytes(rel_path, raw)
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._delete_file_chunks(rel_path)
            for sym in parsed.symbols:
                chunk_text = f"{rel_path}\n{sym.qualified_name}\n{sym.source_code}"
                cur = self._conn.execute(
                    """
                    INSERT INTO code_chunks (
                        rel_path, sha256, symbol_name, qualified_name, kind,
                        signature, start_line, end_line, content
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rel_path,
                        parsed.sha256,
                        sym.name,
                        sym.qualified_name,
                        sym.kind,
                        sym.signature,
                        sym.start_line,
                        sym.end_line,
                        sym.source_code,
                    ),
                )
                chunk_id = int(cur.lastrowid or 0)
                vec_bytes = serialize_float32(self.embedder.embed(chunk_text))
                self._conn.execute(
                    "INSERT INTO vec_chunks (chunk_id, embedding) VALUES (?, ?)",
                    (chunk_id, vec_bytes),
                )
                self._conn.execute(
                    """
                    INSERT INTO chunks_fts (
                        chunk_id, rel_path, qualified_name, signature, content
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        str(chunk_id),
                        rel_path,
                        sym.qualified_name,
                        sym.signature,
                        sym.source_code,
                    ),
                )
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise

    def index_file(self, file_path: Path | str, *, root: Path | None = None) -> bool:
        """Re-parse and re-embed a single file if changed (or prune if deleted)."""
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

        self._repo_map.index_file(resolved, root=active_root)
        if not resolved.is_file():
            with self._conn:
                self._delete_file_chunks(rel)
            return True

        raw = resolved.read_bytes()
        sha = compute_sha256(raw)
        existing = self._conn.execute(
            "SELECT sha256 FROM code_chunks WHERE rel_path = ? LIMIT 1",
            (rel,),
        ).fetchone()
        if existing is not None and str(existing["sha256"]) == sha:
            return False

        self._embed_parsed_file(rel, raw)
        return True

    def sync_index(self, *, root: Path | None = None) -> int:
        """Incrementally sync AST symbols and vector/FTS embeddings for changed files."""
        active_root = (root or self.root).resolve()
        self._repo_map.sync_repo(root=active_root)

        indexed_rows = self._conn.execute("SELECT rel_path, sha256 FROM indexed_files").fetchall()
        indexed_map = {str(r["rel_path"]): str(r["sha256"]) for r in indexed_rows}

        chunk_rows = self._conn.execute(
            "SELECT DISTINCT rel_path, sha256 FROM code_chunks"
        ).fetchall()
        chunk_map = {str(r["rel_path"]): str(r["sha256"]) for r in chunk_rows}

        # Prune chunks for deleted files
        deleted_rels = sorted(set(chunk_map) - set(indexed_map))
        if deleted_rels:
            with self._conn:
                for rel in deleted_rels:
                    self._delete_file_chunks(rel)

        updated = 0
        for rel, sha in sorted(indexed_map.items()):
            if chunk_map.get(rel) == sha:
                continue
            target = active_root / rel
            if not target.is_file():
                continue
            self._embed_parsed_file(rel, target.read_bytes())
            updated += 1
        return updated

    async def _vector_search(self, query: str, *, limit: int) -> list[int]:
        vec_bytes = serialize_float32(self.embedder.embed(query))
        rows = self._conn.execute(
            """
            SELECT chunk_id
            FROM vec_chunks
            WHERE embedding MATCH ? AND k = ?
            ORDER BY distance ASC
            """,
            (vec_bytes, limit),
        ).fetchall()
        return [int(r["chunk_id"]) for r in rows]

    async def _keyword_search(self, query: str, *, limit: int, root: Path) -> list[int]:
        tokens = [t for t in _TOKEN_RE.findall(query) if len(t) >= 2]
        if not tokens:
            return []

        ranked_ids: list[int] = []
        seen: set[int] = set()

        rg_bin = shutil.which("rg")
        if rg_bin is not None:
            pattern = "|".join(re.escape(t) for t in dict.fromkeys(tokens))
            cmd = [rg_bin, "--json", "-i", "-n", "--glob", "*.py"]
            for ignored in sorted(IGNORED_DIRS):
                cmd.extend(["--glob", f"!{ignored}/**"])
            cmd.extend([pattern, str(root)])
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout_b, _ = await proc.communicate()
            hit_counts: dict[int, int] = defaultdict(int)
            for line in stdout_b.decode("utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if event.get("type") != "match":
                    continue
                data = event.get("data") or {}
                raw_path = ((data.get("path") or {}).get("text")) or ""
                line_num = int(data.get("line_number") or 0)
                if not raw_path or line_num < 1:
                    continue
                try:
                    rel = Path(raw_path).resolve().relative_to(root).as_posix()
                except ValueError:
                    continue
                if _is_secret_rel_path(rel):
                    continue
                chunk_row = self._conn.execute(
                    """
                    SELECT id FROM code_chunks
                    WHERE rel_path = ? AND start_line <= ? AND end_line >= ?
                    ORDER BY (end_line - start_line) ASC
                    LIMIT 1
                    """,
                    (rel, line_num, line_num),
                ).fetchone()
                if chunk_row is not None:
                    hit_counts[int(chunk_row["id"])] += 1
            for cid, _ in sorted(hit_counts.items(), key=lambda item: (-item[1], item[0])):
                if cid not in seen:
                    seen.add(cid)
                    ranked_ids.append(cid)

        # Supplement with SQLite FTS5 BM25 over AST chunks
        fts_query = " OR ".join(f'"{t}"' for t in dict.fromkeys(tokens))
        fts_rows = self._conn.execute(
            """
            SELECT chunk_id
            FROM chunks_fts
            WHERE chunks_fts MATCH ?
            ORDER BY bm25(chunks_fts) ASC
            LIMIT ?
            """,
            (fts_query, limit),
        ).fetchall()
        for row in fts_rows:
            cid = int(row["chunk_id"])
            if cid not in seen:
                seen.add(cid)
                ranked_ids.append(cid)

        return ranked_ids[:limit]

    async def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        root: Path | None = None,
    ) -> list[SearchHit]:
        """Search AST chunks using parallel keyword + vector search merged via RRF."""
        if not query.strip():
            raise ValueError("query must be a non-empty string")
        if top_k < 1:
            raise ValueError("top_k must be >= 1")

        active_root = (root or self.root).resolve()
        self.sync_index(root=active_root)

        candidate_k = max(top_k * 4, 20)
        kw_ranked, vec_ranked = await asyncio.gather(
            self._keyword_search(query, limit=candidate_k, root=active_root),
            self._vector_search(query, limit=candidate_k),
        )
        fused = reciprocal_rank_fusion([kw_ranked, vec_ranked], k=RRF_K)[:top_k]
        if not fused:
            return []

        hits: list[SearchHit] = []
        for chunk_id, score in fused:
            row = self._conn.execute(
                """
                SELECT rel_path, symbol_name, qualified_name, kind,
                       signature, start_line, end_line, content
                FROM code_chunks
                WHERE id = ?
                """,
                (chunk_id,),
            ).fetchone()
            if row is None:
                continue
            snippet_lines = str(row["content"]).splitlines()[:12]
            hits.append(
                SearchHit(
                    rel_path=str(row["rel_path"]),
                    symbol_name=str(row["symbol_name"]),
                    qualified_name=str(row["qualified_name"]),
                    kind=str(row["kind"]),
                    signature=str(row["signature"]),
                    start_line=int(row["start_line"]),
                    end_line=int(row["end_line"]),
                    rrf_score=round(score, 6),
                    snippet="\n".join(snippet_lines),
                )
            )
        return hits
