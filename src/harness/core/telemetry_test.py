"""Unit tests for JsonlEventSink."""

import json
from pathlib import Path

import pytest

from harness.core.telemetry import JsonlEventSink


def test_emit_writes_valid_jsonl(tmp_path: Path) -> None:
    log_file = tmp_path / "logs" / "run.jsonl"
    sink = JsonlEventSink(log_file, run_id="test-run-1")
    sink.emit("run_started", {"goal": "fix bug"})
    sink.emit("run_finished", {"status": "completed"})
    sink.close()

    lines = log_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert first["run_id"] == "test-run-1"
    assert first["event_type"] == "run_started"
    assert first["payload"] == {"goal": "fix bug"}
    assert "ts" in first


def test_emit_rejects_poison_inputs(tmp_path: Path) -> None:
    sink = JsonlEventSink(tmp_path / "run.jsonl")
    try:
        with pytest.raises(ValueError, match="non-empty"):
            sink.emit("   ", {})
        with pytest.raises(TypeError, match="dict"):
            sink.emit("valid", "not-a-dict")  # type: ignore[arg-type]
    finally:
        sink.close()
