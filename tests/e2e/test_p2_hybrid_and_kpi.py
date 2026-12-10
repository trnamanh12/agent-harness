"""Stage 5 Exit Gate E2E: live re-embedding search_code and >= 40% token reduction KPI."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from benchmarks.run_benchmark import run_benchmark_suite
from harness.hooks.pipeline import HookedToolExecutor
from harness.hooks.policy import DEFAULT_ALLOWLIST, SecurityPolicy
from harness.resilience.edit_fallback import TieredEditExecutor
from harness.resilience.process_runner import ProcessGroupRunner
from harness.tools.registry import DynamicToolRegistry, HarnessConfig, McpServerConfig


async def test_e2e_search_code_reembeds_immediately_after_edit_file(tmp_path: Path) -> None:
    target = tmp_path / "billing.py"
    target.write_text(
        "def compute_discount(amount: int) -> int:\n    return amount // 10\n",
        encoding="utf-8",
    )

    cfg = HarnessConfig(
        mcp_servers={
            "core": McpServerConfig(
                command=sys.executable,
                args=["-m", "harness.tools.mcp_server"],
            )
        },
        command_allowlist=list(DEFAULT_ALLOWLIST),
    )
    policy = SecurityPolicy(non_interactive=True, command_allowlist=DEFAULT_ALLOWLIST)

    async with DynamicToolRegistry(cfg, cwd=tmp_path) as registry:
        hooked = HookedToolExecutor(
            TieredEditExecutor(registry),
            policy=policy,
            runner=ProcessGroupRunner(),
        )
        await hooked.execute("search_tools", {"query": ""}, cwd=tmp_path)
        initial = await hooked.execute(
            "search_code",
            {"query": "compute_discount", "top_k": 3},
            cwd=tmp_path,
        )
        assert initial.ok, initial.error
        assert "compute_discount" in initial.output

        edit_obs = await hooked.execute(
            "edit_file",
            {
                "path": "billing.py",
                "start_line": 1,
                "end_line": 2,
                "expected_text": (
                    "def compute_discount(amount: int) -> int:\n    return amount // 10"
                ),
                "new_text": (
                    "def calculate_shipping_fee(weight_kg: int) -> int:\n    return weight_kg * 5"
                ),
            },
            cwd=tmp_path,
        )
        assert edit_obs.ok, edit_obs.error

        updated = await hooked.execute(
            "search_code",
            {"query": "shipping fee weight", "top_k": 3},
            cwd=tmp_path,
        )
        assert updated.ok, updated.error
        hits = json.loads(updated.output)
        assert hits
        assert hits[0]["symbol_name"] == "calculate_shipping_fee"
        assert all(h["symbol_name"] != "compute_discount" for h in hits)


async def test_e2e_p2_benchmark_achieves_at_least_40_percent_token_reduction() -> None:
    baseline_path = Path("benchmarks/p1_baseline.json")
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))

    summary = await run_benchmark_suite(mode="p2", live=False, baseline_path=baseline_path)
    assert summary["total_tasks"] == 5
    assert summary["passed_tasks"] == 5
    assert summary["pass_rate"] >= float(baseline["pass_rate"])
    assert summary["comparison"]["token_reduction_pct"] >= 40.0
    assert summary["total_tokens"] <= int(baseline["total_tokens"] * 0.60)
