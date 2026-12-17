"""Unit tests for interactive CLI REPL, approval coordination, and session forking."""

from __future__ import annotations

import io
import json
from pathlib import Path

from harness.cli.main import main, run_agent_session, run_chat_session
from harness.cli.repl import ReplInputCoordinator
from harness.context.session_store import SessionStore
from harness.core.openai_client import MockLLMClient
from harness.core.schemas import LLMResponse, ToolCall


async def test_repl_multi_turn_status_fork_and_approval_without_collision(
    tmp_path: Path,
) -> None:
    target = tmp_path / "note.txt"
    target.write_text("v1\n", encoding="utf-8")

    # Turn 1: write_file (requires approval 'y'), then final text
    # /fork branch_1
    # Turn 2: simple answer on forked branch
    # /status
    # /exit
    stdin_buf = io.StringIO("create note\ny\n/fork branch_1\nfollow up on fork\n/status\n/exit\n")
    stdout_buf = io.StringIO()
    coordinator = ReplInputCoordinator(
        stdin=stdin_buf,
        stdout=stdout_buf,
        enable_mid_turn_input=False,
    )
    llm = MockLLMClient(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="tc_write",
                        name="write_file",
                        arguments={"path": "note.txt", "content": "v2\n"},
                    )
                ],
                total_tokens=20,
            ),
            LLMResponse(content="Updated note.txt.", total_tokens=10),
            LLMResponse(content="Handled on fork.", total_tokens=15),
        ]
    )

    outcomes = await run_chat_session(
        cwd=tmp_path,
        llm_client=llm,
        session_id="main_chat",
        coordinator=coordinator,
        auto_transcript=False,
    )

    assert len(outcomes) == 2
    assert outcomes[0]["final_message"] == "Updated note.txt."
    assert outcomes[1]["final_message"] == "Handled on fork."
    assert target.read_text(encoding="utf-8") == "v2\n"

    out_text = stdout_buf.getvalue()
    assert "[APPROVAL REQUIRED] write_file" in out_text
    assert "[forked] main_chat -> branch_1" in out_text
    assert "session=branch_1" in out_text
    assert "parent=main_chat" in out_text

    store = SessionStore(tmp_path / ".agent" / "sessions.db")
    try:
        main_snap = store.load_session("main_chat")
        fork_snap = store.load_session("branch_1")
        assert main_snap.steps_used == 2
        assert fork_snap.steps_used == 3
        assert fork_snap.parent_session_id == "main_chat"
        assert fork_snap.forked_from_step == 2
    finally:
        store.close()


async def test_resume_with_new_prompt_and_fork_appends_user_turn(tmp_path: Path) -> None:
    llm1 = MockLLMClient([LLMResponse(content="Initial answer.", total_tokens=10)])
    out1 = await run_agent_session(
        goal="First question",
        cwd=tmp_path,
        non_interactive=True,
        llm_client=llm1,
        session_id="sess_1",
        auto_transcript=False,
    )
    assert out1["status"] == "completed"

    llm2 = MockLLMClient([LLMResponse(content="Continued on fork.", total_tokens=12)])
    out2 = await run_agent_session(
        goal="Second question on branch",
        cwd=tmp_path,
        non_interactive=True,
        llm_client=llm2,
        resume_session_id="sess_1",
        fork=True,
        session_id="sess_fork",
        auto_transcript=False,
    )
    assert out2["status"] == "completed"
    assert out2["turn"] == 2
    assert out2["steps_used"] == 2

    sent_messages = llm2.recorded_calls[0]["messages"]
    user_msgs = [m["content"] for m in sent_messages if m["role"] == "user"]
    assert user_msgs == ["First question", "Second question on branch"]

    store = SessionStore(tmp_path / ".agent" / "sessions.db")
    try:
        orig = store.load_session("sess_1")
        forked = store.load_session("sess_fork")
        assert orig.steps_used == 1
        assert forked.steps_used == 2
        assert forked.parent_session_id == "sess_1"
    finally:
        store.close()


def test_cli_chat_subcommand_parses_and_exits_cleanly(tmp_path: Path, monkeypatch: object) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("/exit\n"))  # type: ignore[attr-defined]
    monkeypatch.setattr("sys.stdout", io.StringIO())  # type: ignore[attr-defined]
    llm = MockLLMClient([LLMResponse(content="Hi!", total_tokens=5)])
    code = main(
        [
            "chat",
            "hello",
            "--cwd",
            str(tmp_path),
            "--non-interactive",
            "--no-auto-transcript",
            "--log",
            str(tmp_path / "run.jsonl"),
        ],
        llm_client=llm,
    )
    assert code == 0
    events = [
        json.loads(line)
        for line in (tmp_path / "run.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert any(e["event_type"] == "turn_started" for e in events)
    assert any(e["event_type"] == "turn_idle" for e in events)
