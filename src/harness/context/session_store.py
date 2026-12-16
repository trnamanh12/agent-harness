"""Crash-safe SQLite WAL session and step persistence."""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class SessionSnapshot:
    """Restored session state loaded from SQLite."""

    session_id: str
    goal: str
    cwd: str
    status: str
    steps_used: int
    total_tokens: int
    messages: list[dict[str, Any]]
    completed_tool_call_ids: tuple[str, ...]


@dataclass(frozen=True)
class TrajectoryStep:
    """Single persisted checkpoint step for transcript projection."""

    step_num: int
    created_at: str
    messages: list[dict[str, Any]]
    tool_calls: list[dict[str, Any]]
    tool_outputs: list[dict[str, Any]]
    prompt_tokens: int
    completion_tokens: int
    turn_tokens: int
    total_tokens: int
    duration_ms: float


@dataclass(frozen=True)
class SessionTrajectory:
    """Complete chronological trajectory reconstructed from SessionStore checkpoints."""

    session_id: str
    goal: str
    cwd: str
    status: str
    steps_used: int
    total_tokens: int
    final_message: str
    error: str
    created_at: str
    updated_at: str
    steps: tuple[TrajectoryStep, ...]


class SessionStore:
    """Persists agent sessions and step records in SQLite WAL mode."""

    def __init__(self, db_path: Path | str = Path(".agent/sessions.db")) -> None:
        self.db_path = Path(db_path)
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
            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY,
                goal TEXT NOT NULL,
                cwd TEXT NOT NULL,
                status TEXT NOT NULL,
                steps_used INTEGER NOT NULL DEFAULT 0,
                total_tokens INTEGER NOT NULL DEFAULT 0,
                final_message TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS steps (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                step_num INTEGER NOT NULL,
                messages_json TEXT NOT NULL,
                tool_calls_json TEXT NOT NULL,
                tool_outputs_json TEXT NOT NULL,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                turn_tokens INTEGER NOT NULL DEFAULT 0,
                total_tokens INTEGER NOT NULL DEFAULT 0,
                duration_ms REAL NOT NULL DEFAULT 0.0,
                created_at TEXT NOT NULL,
                UNIQUE(session_id, step_num),
                FOREIGN KEY(session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
            );
            """
        )
        self._ensure_column("sessions", "final_message", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("sessions", "error", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("steps", "turn_tokens", "INTEGER NOT NULL DEFAULT 0")
        self._ensure_column("steps", "duration_ms", "REAL NOT NULL DEFAULT 0.0")
        self._conn.commit()

    def _ensure_column(self, table: str, column: str, col_def: str) -> None:
        cols = {
            str(r["name"]) for r in self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if column not in cols:
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}")

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        self._conn.close()

    def create_session(
        self,
        *,
        goal: str,
        cwd: Path | str,
        session_id: str | None = None,
    ) -> str:
        """Create a new session row (or return existing ID if already present)."""
        if not goal.strip():
            raise ValueError("goal must be a non-empty string")
        sid = session_id or uuid.uuid4().hex[:12]
        now = datetime.now(UTC).isoformat()
        with self._conn:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO sessions (
                    session_id, goal, cwd, status, steps_used, total_tokens, created_at, updated_at
                ) VALUES (?, ?, ?, 'in_progress', 0, 0, ?, ?)
                """,
                (sid, goal, str(cwd), now, now),
            )
        return sid

    def record_step(
        self,
        *,
        session_id: str,
        step_num: int,
        messages: list[dict[str, Any]],
        tool_calls: list[dict[str, Any]],
        tool_outputs: list[dict[str, Any]],
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        turn_tokens: int = 0,
        duration_ms: float = 0.0,
        status: str = "in_progress",
    ) -> None:
        """Atomically persist one completed step and update session totals (idempotent)."""
        if step_num < 1:
            raise ValueError("step_num must be >= 1")
        now = datetime.now(UTC).isoformat()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO steps (
                    session_id, step_num, messages_json, tool_calls_json,
                    tool_outputs_json, prompt_tokens, completion_tokens,
                    turn_tokens, total_tokens, duration_ms, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    step_num,
                    json.dumps(messages, default=str),
                    json.dumps(tool_calls, default=str),
                    json.dumps(tool_outputs, default=str),
                    int(prompt_tokens),
                    int(completion_tokens),
                    int(turn_tokens),
                    int(total_tokens),
                    float(duration_ms),
                    now,
                ),
            )
            if cur.rowcount > 0:
                self._conn.execute(
                    """
                    UPDATE sessions
                    SET steps_used = MAX(steps_used, ?),
                        total_tokens = ?,
                        status = ?,
                        updated_at = ?
                    WHERE session_id = ?
                    """,
                    (step_num, int(total_tokens), status, now, session_id),
                )
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise

    def mark_status(
        self,
        session_id: str,
        status: str,
        *,
        final_message: str | None = None,
        error: str | None = None,
    ) -> None:
        """Update terminal or current status and optional outcome text on a session."""
        now = datetime.now(UTC).isoformat()
        with self._conn:
            self._conn.execute(
                """
                UPDATE sessions
                SET status = ?,
                    final_message = COALESCE(?, final_message),
                    error = COALESCE(?, error),
                    updated_at = ?
                WHERE session_id = ?
                """,
                (status, final_message, error, now, session_id),
            )

    def load_session(self, session_id: str) -> SessionSnapshot:
        """Load session metadata and ordered messages from persisted steps."""
        row = self._conn.execute(
            "SELECT * FROM sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"Session not found: {session_id}")

        step_rows = self._conn.execute(
            """
            SELECT step_num, messages_json, tool_calls_json
            FROM steps
            WHERE session_id = ?
            ORDER BY step_num ASC
            """,
            (session_id,),
        ).fetchall()

        messages: list[dict[str, Any]] = []
        completed_ids: list[str] = []
        for srow in step_rows:
            step_msgs = json.loads(srow["messages_json"])
            messages.extend(step_msgs)
            for tc in json.loads(srow["tool_calls_json"]):
                tc_id = tc.get("id")
                if tc_id:
                    completed_ids.append(str(tc_id))

        return SessionSnapshot(
            session_id=str(row["session_id"]),
            goal=str(row["goal"]),
            cwd=str(row["cwd"]),
            status=str(row["status"]),
            steps_used=int(row["steps_used"]),
            total_tokens=int(row["total_tokens"]),
            messages=messages,
            completed_tool_call_ids=tuple(completed_ids),
        )

    def load_trajectory(self, session_id: str) -> SessionTrajectory:
        """Load ordered checkpoint steps and session metadata for transcript projection."""
        row = self._conn.execute(
            "SELECT * FROM sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"Session not found: {session_id}")

        step_rows = self._conn.execute(
            """
            SELECT step_num, messages_json, tool_calls_json, tool_outputs_json,
                   prompt_tokens, completion_tokens, turn_tokens, total_tokens,
                   duration_ms, created_at
            FROM steps
            WHERE session_id = ?
            ORDER BY step_num ASC
            """,
            (session_id,),
        ).fetchall()

        steps: list[TrajectoryStep] = []
        for srow in step_rows:
            steps.append(
                TrajectoryStep(
                    step_num=int(srow["step_num"]),
                    created_at=str(srow["created_at"]),
                    messages=json.loads(srow["messages_json"]),
                    tool_calls=json.loads(srow["tool_calls_json"]),
                    tool_outputs=json.loads(srow["tool_outputs_json"]),
                    prompt_tokens=int(srow["prompt_tokens"]),
                    completion_tokens=int(srow["completion_tokens"]),
                    turn_tokens=int(srow["turn_tokens"]),
                    total_tokens=int(srow["total_tokens"]),
                    duration_ms=float(srow["duration_ms"]),
                )
            )

        return SessionTrajectory(
            session_id=str(row["session_id"]),
            goal=str(row["goal"]),
            cwd=str(row["cwd"]),
            status=str(row["status"]),
            steps_used=int(row["steps_used"]),
            total_tokens=int(row["total_tokens"]),
            final_message=str(row["final_message"] or ""),
            error=str(row["error"] or ""),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            steps=tuple(steps),
        )
