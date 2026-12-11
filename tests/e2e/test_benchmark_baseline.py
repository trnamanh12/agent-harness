"""E2E verification for Stage 1 Golden Benchmark harness and 210-file fixture repo."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from benchmarks.fixture_repo import build_fixture_repo
from benchmarks.run_benchmark import run_benchmark_suite
from benchmarks.tasks import BENCHMARK_TASKS


def test_fixture_repo_has_over_200_files_and_initial_failures(tmp_path: Path) -> None:
    files = build_fixture_repo(tmp_path)
    assert len(files) >= 200
    assert (tmp_path / "pkg_core" / "paginator.py").read_text(encoding="utf-8").count("\n") > 900

    for task in BENCHMARK_TASKS:
        res = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", task.test_file],
            cwd=tmp_path,
            env={"PYTHONPATH": str(tmp_path), "PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode != 0, f"Expected {task.test_file} to fail before fix"


async def test_p1_baseline_benchmark_runs_cleanly() -> None:
    summary = await run_benchmark_suite(mode="p1", live=False)
    assert summary["repo_file_count"] >= 200
    assert summary["total_tasks"] == 5
    assert summary["passed_tasks"] == 5
    assert summary["pass_rate"] == 1.0
    assert summary["total_tokens"] > 0
    assert summary["steps"] == 30


async def test_benchmark_live_gemini_requires_gemini_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        await run_benchmark_suite(
            mode="p1",
            live=True,
            model="gemini-2.5-flash",
            provider="gemini",
            thinking_level="medium",
        )
