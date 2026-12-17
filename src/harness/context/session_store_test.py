"""Unit tests for SQLite WAL SessionStore."""

from __future__ import annotations

from pathlib import Path

import pytest

from harness.context.session_store import SessionStore


def test_session_store_uses_wal_and_persists_steps_idempotently(tmp_path: Path) -> None:
    db_path = tmp_path / ".agent" / "sessions.db"
    store = SessionStore(db_path)
    try:
        mode = store._conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"

        sid = store.create_session(goal="Fix bug", cwd=tmp_path, session_id="sess_1")
        step1_msgs = [
            {"role": "assistant", "content": "", "tool_calls": [{"id": "tc1"}]},
            {"role": "tool", "tool_call_id": "tc1", "name": "read_file", "content": "1: x"},
        ]
        store.record_step(
            session_id=sid,
            step_num=1,
            messages=step1_msgs,
            tool_calls=[{"id": "tc1", "name": "read_file", "arguments": {"path": "a.py"}}],
            tool_outputs=[{"tool_call_id": "tc1", "name": "read_file", "ok": True}],
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
            status="in_progress",
        )
        # Re-applying exact same step_num must be idempotent (arrives twice gate)
        store.record_step(
            session_id=sid,
            step_num=1,
            messages=step1_msgs,
            tool_calls=[{"id": "tc1", "name": "read_file", "arguments": {"path": "a.py"}}],
            tool_outputs=[{"tool_call_id": "tc1", "name": "read_file", "ok": True}],
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=999,
            status="in_progress",
        )

        snap = store.load_session(sid)
        assert snap.session_id == "sess_1"
        assert snap.goal == "Fix bug"
        assert snap.steps_used == 1
        assert snap.total_tokens == 15
        assert snap.completed_tool_call_ids == ("tc1",)
        assert len(snap.messages) == 2
    finally:
        store.close()


def test_session_store_preserves_extra_content_for_resume(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / ".agent" / "sessions.db")
    try:
        sid = store.create_session(goal="Resume with signature", cwd=tmp_path, session_id="sig_1")
        meta = {"google": {"thought_signature": "3q2+7w=="}}
        store.record_step(
            session_id=sid,
            step_num=1,
            messages=[
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "tc_sig",
                            "type": "function",
                            "function": {"name": "read_file", "arguments": '{"path": "a.py"}'},
                            "extra_content": meta,
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": "tc_sig", "name": "read_file", "content": "1: ok"},
            ],
            tool_calls=[
                {
                    "id": "tc_sig",
                    "name": "read_file",
                    "arguments": {"path": "a.py"},
                    "extra_content": meta,
                }
            ],
            tool_outputs=[{"tool_call_id": "tc_sig", "name": "read_file", "ok": True}],
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
            status="in_progress",
        )
        snap = store.load_session(sid)
        assert snap.messages[0]["tool_calls"][0]["extra_content"] == meta
    finally:
        store.close()


def test_session_store_raises_on_missing_session_or_bad_input(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.db")
    try:
        with pytest.raises(KeyError, match="Session not found"):
            store.load_session("missing")
        with pytest.raises(ValueError, match="goal"):
            store.create_session(goal="   ", cwd=tmp_path)
    finally:
        store.close()


def test_session_store_fork_session_copies_steps_and_metadata(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.db")
    try:
        src = store.create_session(goal="Main branch", cwd=tmp_path, session_id="src_1")
        for idx in (1, 2, 3):
            store.record_step(
                session_id=src,
                step_num=idx,
                turn_num=1 if idx <= 2 else 2,
                messages=[{"role": "assistant", "content": f"step {idx}"}],
                tool_calls=[],
                tool_outputs=[],
                prompt_tokens=10,
                completion_tokens=5,
                total_tokens=idx * 15,
                status="idle",
            )

        fork_id = store.fork_session(src, new_session_id="branch_a", up_to_step=2)
        fork_snap = store.load_session(fork_id)
        assert fork_snap.session_id == "branch_a"
        assert fork_snap.parent_session_id == "src_1"
        assert fork_snap.forked_from_step == 2
        assert fork_snap.steps_used == 2
        assert fork_snap.total_tokens == 30
        assert fork_snap.turn_count == 1
        assert len(fork_snap.messages) == 2

        src_snap = store.load_session(src)
        assert src_snap.steps_used == 3
        assert src_snap.turn_count == 2
    finally:
        store.close()
