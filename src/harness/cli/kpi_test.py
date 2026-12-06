"""Unit tests for KPI report computation."""

from pathlib import Path

from harness.cli.kpi import compute_kpi_report, format_kpi_report
from harness.core.telemetry import JsonlEventSink


def test_kpi_report_calculates_rates_latency_and_cost(tmp_path: Path) -> None:
    log_path = tmp_path / "run.jsonl"
    sink = JsonlEventSink(log_path, run_id="r1")
    sink.emit(
        "tool_result", {"tool_call_id": "1", "name": "read_file", "ok": True, "duration_ms": 10.0}
    )
    sink.emit(
        "tool_result", {"tool_call_id": "2", "name": "edit_file", "ok": False, "duration_ms": 50.0}
    )
    sink.emit(
        "tool_result", {"tool_call_id": "3", "name": "run_shell", "ok": True, "duration_ms": 100.0}
    )
    sink.emit("run_finished", {"status": "completed", "steps_used": 2, "total_tokens": 1000})
    sink.emit(
        "run_finished", {"status": "max_steps_exceeded", "steps_used": 15, "total_tokens": 500}
    )
    sink.close()

    report = compute_kpi_report(log_path)
    assert report.total_runs == 2
    assert report.completed_runs == 1
    assert report.task_success_rate == 0.5
    assert report.total_tool_calls == 3
    assert report.successful_tool_calls == 2
    assert report.p95_tool_latency_ms == 100.0
    assert report.total_tokens == 1500
    assert "Task Success Rate : 50.0%" in format_kpi_report(report)
