"""KPI report computation from JSONL telemetry logs."""

from __future__ import annotations

import json
import math
from pathlib import Path

from pydantic import BaseModel


class KpiReport(BaseModel):
    """Aggregated operational KPIs across logged agent runs."""

    total_runs: int
    completed_runs: int
    task_success_rate: float
    total_tool_calls: int
    successful_tool_calls: int
    tool_success_rate: float
    avg_tool_latency_ms: float
    p95_tool_latency_ms: float
    total_tokens: int
    estimated_cost_usd: float


def compute_kpi_report(
    log_path: Path | str = Path("logs/run.jsonl"),
    *,
    cost_per_1m_tokens: float = 0.60,
) -> KpiReport:
    """Parse JSONL telemetry events and compute KPI summary metrics."""
    path = Path(log_path)
    if not path.is_file():
        raise FileNotFoundError(f"Telemetry log not found: {path}")

    total_runs = 0
    completed_runs = 0
    total_tool_calls = 0
    successful_tool_calls = 0
    latencies: list[float] = []
    total_tokens = 0

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        record = json.loads(line)
        event_type = record.get("event_type")
        payload = record.get("payload") or {}

        if event_type == "run_finished":
            total_runs += 1
            if payload.get("status") == "completed":
                completed_runs += 1
            total_tokens += int(payload.get("total_tokens") or 0)
        elif event_type == "tool_result":
            total_tool_calls += 1
            if payload.get("ok"):
                successful_tool_calls += 1
            latencies.append(float(payload.get("duration_ms") or 0.0))

    task_success_rate = (completed_runs / total_runs) if total_runs else 0.0
    tool_success_rate = (successful_tool_calls / total_tool_calls) if total_tool_calls else 0.0
    avg_latency = (sum(latencies) / len(latencies)) if latencies else 0.0
    if latencies:
        sorted_lat = sorted(latencies)
        p95_idx = min(len(sorted_lat) - 1, max(0, math.ceil(0.95 * len(sorted_lat)) - 1))
        p95_latency = sorted_lat[p95_idx]
    else:
        p95_latency = 0.0
    estimated_cost = (total_tokens / 1_000_000.0) * cost_per_1m_tokens

    return KpiReport(
        total_runs=total_runs,
        completed_runs=completed_runs,
        task_success_rate=round(task_success_rate, 4),
        total_tool_calls=total_tool_calls,
        successful_tool_calls=successful_tool_calls,
        tool_success_rate=round(tool_success_rate, 4),
        avg_tool_latency_ms=round(avg_latency, 2),
        p95_tool_latency_ms=round(p95_latency, 2),
        total_tokens=total_tokens,
        estimated_cost_usd=round(estimated_cost, 6),
    )


def format_kpi_report(report: KpiReport) -> str:
    """Format a KpiReport for terminal output."""
    return "\n".join(
        [
            "=== Agent Harness KPI Report ===",
            f"Task Success Rate : {report.task_success_rate * 100:.1f}% "
            f"({report.completed_runs}/{report.total_runs})",
            f"Tool Success Rate : {report.tool_success_rate * 100:.1f}% "
            f"({report.successful_tool_calls}/{report.total_tool_calls})",
            f"Tool Latency (avg): {report.avg_tool_latency_ms:.2f} ms",
            f"Tool Latency (p95): {report.p95_tool_latency_ms:.2f} ms",
            f"Total Tokens      : {report.total_tokens}",
            f"Estimated Cost    : ${report.estimated_cost_usd:.6f}",
        ]
    )
