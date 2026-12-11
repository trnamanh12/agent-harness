"""E2E crash-recovery test: SIGKILL CLI at step 4, --resume, zero duplicate tools."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


def _make_chat_response(
    *,
    content: str = "",
    tool_calls: list[dict[str, Any]] | None = None,
    total_tokens: int = 20,
) -> dict[str, Any]:
    msg: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "choices": [{"index": 0, "message": msg, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": total_tokens},
    }


def test_e2e_sigkill_at_step_4_and_resume_with_zero_duplicate_tools(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (tmp_path / "test_app.py").write_text(
        "from app import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )

    step5_reached = threading.Event()
    allow_step5_finish = threading.Event()
    seen_requests: list[list[dict[str, Any]]] = []
    lock = threading.Lock()

    scripted_turns = [
        _make_chat_response(
            tool_calls=[
                {
                    "id": "tc_step1",
                    "type": "function",
                    "function": {"name": "search_tools", "arguments": json.dumps({"query": ""})},
                }
            ]
        ),
        _make_chat_response(
            tool_calls=[
                {
                    "id": "tc_step2",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": json.dumps({"path": "app.py", "start_line": 1, "end_line": 2}),
                    },
                }
            ]
        ),
        _make_chat_response(
            tool_calls=[
                {
                    "id": "tc_step3",
                    "type": "function",
                    "function": {
                        "name": "edit_file",
                        "arguments": json.dumps(
                            {
                                "path": "app.py",
                                "start_line": 2,
                                "end_line": 2,
                                "expected_text": "    return a - b",
                                "new_text": "    return a + b",
                            }
                        ),
                    },
                }
            ]
        ),
        _make_chat_response(
            tool_calls=[
                {
                    "id": "tc_step4",
                    "type": "function",
                    "function": {
                        "name": "run_shell",
                        "arguments": json.dumps({"command": f"{sys.executable} -m pytest -q"}),
                    },
                }
            ]
        ),
        _make_chat_response(content="Resumed and verified all tests pass."),
    ]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return None

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            with lock:
                turn_idx = len(seen_requests)
                seen_requests.append(body["messages"])

            if turn_idx == 4:
                step5_reached.set()
                allow_step5_finish.wait(timeout=10.0)

            payload = json.dumps(scripted_turns[min(turn_idx, len(scripted_turns) - 1)]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    log_path = tmp_path / "logs" / "run.jsonl"
    env = dict(os.environ)
    env["OPENAI_API_KEY"] = "sk-test-offline"
    env["OPENAI_BASE_URL"] = f"http://127.0.0.1:{port}/v1"
    # Pin OpenAI provider/model so a local developer .env cannot redirect this offline test.
    env["HARNESS_PROVIDER"] = "openai"
    env["HARNESS_MODEL"] = "gpt-4o-mini"
    env["HARNESS_THINKING_LEVEL"] = ""

    try:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "harness.cli.main",
                "run",
                "Fix add() in app.py",
                "--non-interactive",
                "--cwd",
                str(tmp_path),
                "--log",
                str(log_path),
                "--session-id",
                "crash_sess",
            ],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert step5_reached.wait(timeout=15.0), "CLI did not reach step 5 after completing step 4"
        # Wait briefly to ensure step 4 SQLite commit is durable before SIGKILL
        db_path = tmp_path / ".agent" / "sessions.db"
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if db_path.is_file():
                conn = sqlite3.connect(str(db_path))
                count = conn.execute(
                    "SELECT COUNT(*) FROM steps WHERE session_id = 'crash_sess'"
                ).fetchone()[0]
                conn.close()
                if count >= 4:
                    break
            time.sleep(0.05)

        proc.kill()  # SIGKILL mid-run
        proc.wait(timeout=5.0)

        # Allow turn 5 to respond on resume
        allow_step5_finish.set()
        resumed = subprocess.run(
            [
                sys.executable,
                "-m",
                "harness.cli.main",
                "run",
                "--resume",
                "crash_sess",
                "--non-interactive",
                "--cwd",
                str(tmp_path),
                "--log",
                str(log_path),
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert resumed.returncode == 0, f"Resume failed: {resumed.stderr}"
        assert "Resumed and verified" in resumed.stdout

        events = [
            json.loads(line)
            for line in log_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        tool_calls = [
            e["payload"]["tool_call_id"] for e in events if e["event_type"] == "tool_call"
        ]
        assert tool_calls == ["tc_step1", "tc_step2", "tc_step3", "tc_step4"]

        conn = sqlite3.connect(str(db_path))
        row = conn.execute(
            "SELECT status, steps_used FROM sessions WHERE session_id = 'crash_sess'"
        ).fetchone()
        conn.close()
        assert row == ("completed", 5)
    finally:
        allow_step5_finish.set()
        server.shutdown()
        server.server_close()
