"""Unit tests for Markdown transcript projection, redaction, and truncation."""

from __future__ import annotations

from pathlib import Path

from harness.context.session_store import SessionStore
from harness.context.transcript import (
    load_trajectory_from_jsonl,
    project_session_transcript,
    redact_and_truncate,
    redact_secrets,
    write_transcript_artifact,
)
from harness.core.telemetry import JsonlEventSink


def test_redact_secrets_masks_tokens_and_credentials() -> None:
    raw = (
        "OPENAI_API_KEY=sk-proj-1234567890abcdef123456\n"
        "GEMINI=AIzaSyDummyKeyValue1234567890abcdef\n"
        "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload.sig\n"
        "https://user:supersecretpass@example.com/repo.git\n"
        "password: my_secret_password\n"
    )
    masked = redact_secrets(raw)
    assert "sk-proj-1234567890abcdef123456" not in masked
    assert "AIzaSyDummyKeyValue1234567890abcdef" not in masked
    assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in masked
    assert "supersecretpass" not in masked
    assert "my_secret_password" not in masked
    assert "[REDACTED]" in masked


def test_redact_and_truncate_redacts_before_truncating() -> None:
    text = "token=AIzaSyDummyKeyValue1234567890abcdef " + ("x" * 200)
    result = redact_and_truncate(text, max_chars=50)
    assert "AIzaSyDummyKeyValue1234567890abcdef" not in result
    assert "[REDACTED]" in result
    assert "... [truncated " in result


def test_project_session_transcript_from_checkpoints_and_atomic_write(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / ".agent" / "sessions.db")
    try:
        sid = store.create_session(goal="Fix bug in calc.py", cwd=tmp_path, session_id="sess-1")
        store.record_step(
            session_id=sid,
            step_num=1,
            messages=[
                {"role": "assistant", "content": "Inspecting calc.py"},
                {"role": "tool", "tool_call_id": "tc1", "name": "read_file", "content": "ok"},
            ],
            tool_calls=[
                {
                    "id": "tc1",
                    "name": "read_file",
                    "arguments": {"path": "calc.py", "token": "sk-1234567890abcdef1234"},
                }
            ],
            tool_outputs=[
                {
                    "tool_call_id": "tc1",
                    "name": "read_file",
                    "ok": True,
                    "output": "API_KEY=secretvalue12345\n" + ("a" * 1500),
                    "duration_ms": 12.5,
                }
            ],
            prompt_tokens=10,
            completion_tokens=20,
            turn_tokens=30,
            total_tokens=30,
            duration_ms=45.6,
            status="in_progress",
        )
        store.record_step(
            session_id=sid,
            step_num=2,
            messages=[{"role": "assistant", "content": "All tests pass now."}],
            tool_calls=[],
            tool_outputs=[],
            prompt_tokens=15,
            completion_tokens=10,
            turn_tokens=25,
            total_tokens=55,
            duration_ms=22.1,
            status="completed",
        )
        store.mark_status(sid, "completed", final_message="All tests pass now.")

        md = project_session_transcript(store, sid, max_output_chars=120)
        assert "`sess-1`" in md
        assert "Fix bug in calc.py" in md
        assert "`completed`" in md
        assert "**total_tokens:** 55" in md
        assert "### Step 1" in md
        assert "### Step 2" in md
        assert "#### Span: `llm_turn`" in md
        assert "**duration_ms:** 45.60" in md
        assert "**`tool_call` `read_file`** (`id=tc1`)" in md
        assert "**`tool_result` `read_file`** (`ok=true`, `duration_ms=12.50`)" in md
        assert "sk-1234567890abcdef1234" not in md
        assert "secretvalue12345" not in md
        assert "[REDACTED]" in md
        assert "... [truncated " in md
        assert "## Final Message" in md
        assert "All tests pass now." in md

        out = write_transcript_artifact(md, tmp_path / "logs" / "transcripts" / f"{sid}.md")
        assert out.is_file()
        assert out.read_text(encoding="utf-8") == md
    finally:
        store.close()


def test_load_trajectory_from_jsonl_event_history(tmp_path: Path) -> None:
    log_path = tmp_path / "run.jsonl"
    sink = JsonlEventSink(log_path, run_id="run-old")
    sink.emit("run_started", {"session_id": "s-old", "goal": "Old goal", "cwd": str(tmp_path)})
    sink.emit("run_finished", {"status": "completed", "steps_used": 0, "total_tokens": 5})
    sink.close()

    sink2 = JsonlEventSink(log_path, run_id="run-new")
    sink2.emit("run_started", {"session_id": "s-new", "goal": "New goal", "cwd": str(tmp_path)})
    sink2.emit(
        "llm_turn",
        {
            "step": 1,
            "content": "Calling tool",
            "prompt_tokens": 5,
            "completion_tokens": 5,
            "tokens": 10,
            "total_tokens": 10,
            "duration_ms": 18.2,
        },
    )
    sink2.emit(
        "tool_call",
        {"step": 1, "tool_call_id": "c1", "name": "search_tools", "arguments": {"query": "read"}},
    )
    sink2.emit(
        "tool_result",
        {
            "step": 1,
            "tool_call_id": "c1",
            "name": "search_tools",
            "ok": True,
            "output": "read_file",
            "duration_ms": 3.4,
        },
    )
    sink2.emit(
        "run_finished",
        {
            "status": "completed",
            "steps_used": 1,
            "total_tokens": 10,
            "final_message": "Done.",
        },
    )
    sink2.close()

    traj = load_trajectory_from_jsonl(log_path)
    assert traj.session_id == "s-new"
    assert traj.goal == "New goal"
    assert traj.status == "completed"
    assert traj.total_tokens == 10
    assert traj.final_message == "Done."
    assert len(traj.steps) == 1
    assert traj.steps[0].duration_ms == 18.2
    assert traj.steps[0].tool_calls[0]["name"] == "search_tools"

    old_traj = load_trajectory_from_jsonl(log_path, run_id="run-old")
    assert old_traj.session_id == "s-old"
