"""Golden benchmark runner for Project 1 baseline and Project 2 comparisons."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from benchmarks.fixture_repo import build_fixture_repo
from benchmarks.tasks import BENCHMARK_TASKS, BenchmarkTask
from harness.cli.main import build_llm_client, load_harness_env
from harness.context.session_context import SessionContextProvider
from harness.context.session_store import SessionStore
from harness.core.agent_loop import BoundedAgentLoop
from harness.core.gemini_client import ThinkingLevelOption
from harness.core.openai_client import LLMClient
from harness.core.schemas import LLMResponse, LoopConfig, ToolCall
from harness.core.telemetry import JsonlEventSink
from harness.hooks.pipeline import HookedToolExecutor
from harness.hooks.policy import DEFAULT_ALLOWLIST, SecurityPolicy
from harness.resilience.edit_fallback import TieredEditExecutor
from harness.resilience.process_runner import ProcessGroupRunner
from harness.tools.registry import DynamicToolRegistry, HarnessConfig, McpServerConfig


def _estimate_tokens(payload: object) -> int:
    raw = json.dumps(payload, default=str)
    return max(1, len(raw) // 4)


class _P1OfflinePolicyLLM:
    """Deterministic Project 1 agent policy: discovers tools, reads full files, edits, tests."""

    def __init__(self, task: BenchmarkTask) -> None:
        self.task = task
        self.turn = 0

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        self.turn += 1
        prompt_tokens = _estimate_tokens({"messages": messages, "tools": tools or []})

        if self.turn == 1:
            calls = [ToolCall(id="p1_search", name="search_tools", arguments={"query": ""})]
            return self._reply(prompt_tokens, tool_calls=calls)
        if self.turn == 2:
            calls = [
                ToolCall(
                    id="p1_repro",
                    name="run_shell",
                    arguments={"command": f"{sys.executable} -m pytest -q {self.task.test_file}"},
                )
            ]
            return self._reply(prompt_tokens, tool_calls=calls)
        if self.turn == 3:
            calls = [
                ToolCall(
                    id=f"p1_read_{idx}",
                    name="read_file",
                    arguments={"path": patch.path, "start_line": 1},
                )
                for idx, patch in enumerate(self.task.patches)
            ]
            return self._reply(prompt_tokens, tool_calls=calls)
        if self.turn == 4:
            calls = [
                ToolCall(
                    id=f"p1_edit_{idx}",
                    name="edit_file",
                    arguments={
                        "path": patch.path,
                        "start_line": patch.start_line,
                        "end_line": patch.end_line,
                        "expected_text": patch.expected_text,
                        "new_text": patch.new_text,
                    },
                )
                for idx, patch in enumerate(self.task.patches)
            ]
            return self._reply(prompt_tokens, tool_calls=calls)
        if self.turn == 5:
            calls = [
                ToolCall(
                    id="p1_verify",
                    name="run_shell",
                    arguments={"command": f"{sys.executable} -m pytest -q {self.task.test_file}"},
                )
            ]
            return self._reply(prompt_tokens, tool_calls=calls)

        msg = f"Fixed {self.task.task_id} and verified {self.task.test_file} passes."
        return self._reply(prompt_tokens, content=msg)

    def _reply(
        self,
        prompt_tokens: int,
        *,
        content: str = "",
        tool_calls: list[ToolCall] | None = None,
    ) -> LLMResponse:
        calls = tool_calls or []
        completion_tokens = _estimate_tokens(
            {"content": content, "tool_calls": [tc.model_dump() for tc in calls]}
        )
        return LLMResponse(
            content=content,
            tool_calls=calls,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
        )


class _P2OfflinePolicyLLM(_P1OfflinePolicyLLM):
    """Project 2 agent policy: uses search_code + read_symbol instead of full-file reads."""

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        self.turn += 1
        prompt_tokens = _estimate_tokens({"messages": messages, "tools": tools or []})

        if self.turn == 1:
            calls = [ToolCall(id="p2_search_tools", name="search_tools", arguments={"query": ""})]
            return self._reply(prompt_tokens, tool_calls=calls)
        if self.turn == 2:
            calls = [
                ToolCall(
                    id="p2_search_code",
                    name="search_code",
                    arguments={"query": self.task.goal, "top_k": 5},
                ),
                ToolCall(
                    id="p2_repro",
                    name="run_shell",
                    arguments={"command": f"{sys.executable} -m pytest -q {self.task.test_file}"},
                ),
            ]
            return self._reply(prompt_tokens, tool_calls=calls)
        if self.turn == 3:
            calls = [
                ToolCall(
                    id=f"p2_read_sym_{idx}",
                    name="read_symbol",
                    arguments={"file_path": patch.path, "symbol_name": patch.symbol_name},
                )
                for idx, patch in enumerate(self.task.patches)
            ]
            return self._reply(prompt_tokens, tool_calls=calls)
        if self.turn == 4:
            calls = [
                ToolCall(
                    id=f"p2_edit_{idx}",
                    name="edit_file",
                    arguments={
                        "path": patch.path,
                        "start_line": patch.start_line,
                        "end_line": patch.end_line,
                        "expected_text": patch.expected_text,
                        "new_text": patch.new_text,
                    },
                )
                for idx, patch in enumerate(self.task.patches)
            ]
            return self._reply(prompt_tokens, tool_calls=calls)
        if self.turn == 5:
            calls = [
                ToolCall(
                    id="p2_verify",
                    name="run_shell",
                    arguments={"command": f"{sys.executable} -m pytest -q {self.task.test_file}"},
                )
            ]
            return self._reply(prompt_tokens, tool_calls=calls)

        msg = f"Fixed {self.task.task_id} via search_code + read_symbol and verified pytest."
        return self._reply(prompt_tokens, content=msg)


def _run_pytest_check(repo_dir: Path, test_file: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_dir)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", test_file],
        cwd=repo_dir,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


async def _run_single_task(
    task: BenchmarkTask,
    *,
    mode: str = "p1",
    live: bool = False,
    model: str = "gpt-4o-mini",
    provider: str = "auto",
    thinking_level: ThinkingLevelOption | None = None,
) -> tuple[dict[str, Any], int]:
    with tempfile.TemporaryDirectory(prefix=f"bench_{task.task_id}_") as tmp:
        workspace = Path(tmp)
        repo_dir = workspace / "repo"
        created_files = build_fixture_repo(repo_dir)
        if len(created_files) < 200:
            raise RuntimeError(f"Expected >= 200 fixture files, got {len(created_files)}")

        pre_check = _run_pytest_check(repo_dir, task.test_file)
        if pre_check.returncode == 0:
            raise RuntimeError(f"Expected {task.test_file} to fail before fix, but it passed")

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
        llm: LLMClient
        if live:
            llm = build_llm_client(
                model=model,
                provider=provider,
                thinking_level=thinking_level,
            )
        else:
            llm = _P2OfflinePolicyLLM(task) if mode == "p2" else _P1OfflinePolicyLLM(task)

        loop_cfg = LoopConfig(max_steps=15, max_tokens=500_000)
        store: SessionStore | None = None
        context_provider: SessionContextProvider | None = None
        if mode == "p2":
            store = SessionStore(repo_dir / ".agent" / "sessions.db")
            context_provider = SessionContextProvider.start(
                store=store,
                goal=task.goal,
                cwd=repo_dir,
                system_prompt=loop_cfg.system_prompt,
            )

        sink = JsonlEventSink(workspace / "logs" / "run.jsonl")
        t0 = time.monotonic()
        try:
            async with DynamicToolRegistry(cfg, cwd=repo_dir) as registry:
                tiered = TieredEditExecutor(registry)
                hooked = HookedToolExecutor(
                    tiered,
                    policy=policy,
                    runner=ProcessGroupRunner(),
                )
                loop = BoundedAgentLoop(
                    llm=llm,
                    tools=hooked,
                    sink=sink,
                    context=context_provider,
                    config=loop_cfg,
                )
                outcome = await loop.run(task.goal, cwd=repo_dir)
                if store is not None and context_provider is not None:
                    store.mark_status(
                        context_provider.session_id,
                        str(outcome.get("status", "error")),
                    )
        finally:
            sink.close()
            if store is not None:
                store.close()
        latency_sec = round(time.monotonic() - t0, 4)

        post_check = _run_pytest_check(repo_dir, task.test_file)
        passed = outcome.get("status") == "completed" and post_check.returncode == 0
        record = {
            "task_id": task.task_id,
            "test_file": task.test_file,
            "passed": passed,
            "status": outcome.get("status"),
            "steps": int(outcome.get("steps_used") or 0),
            "total_tokens": int(outcome.get("total_tokens") or 0),
            "latency_sec": latency_sec,
        }
        return record, len(created_files)


async def run_benchmark_suite(
    *,
    mode: str = "p1",
    live: bool = False,
    model: str = "gpt-4o-mini",
    provider: str = "auto",
    thinking_level: ThinkingLevelOption | None = None,
    baseline_path: Path = Path("benchmarks/p1_baseline.json"),
) -> dict[str, Any]:
    """Execute all 5 benchmark tasks and aggregate KPI metrics."""
    if mode not in {"p1", "p2"}:
        raise ValueError(f"Unsupported benchmark mode '{mode}' (expected 'p1' or 'p2').")

    results: list[dict[str, Any]] = []
    repo_file_count = 0
    for task in BENCHMARK_TASKS:
        record, file_count = await _run_single_task(
            task,
            mode=mode,
            live=live,
            model=model,
            provider=provider,
            thinking_level=thinking_level,
        )
        repo_file_count = file_count
        results.append(record)

    total_tasks = len(results)
    passed_tasks = sum(1 for r in results if r["passed"])
    total_tokens = sum(r["total_tokens"] for r in results)
    total_steps = sum(r["steps"] for r in results)
    total_latency_sec = round(sum(r["latency_sec"] for r in results), 4)
    pass_rate = round(passed_tasks / total_tasks, 4) if total_tasks else 0.0

    summary: dict[str, Any] = {
        "mode": mode,
        "live": live,
        "repo_file_count": repo_file_count,
        "total_tasks": total_tasks,
        "passed_tasks": passed_tasks,
        "pass_rate": pass_rate,
        "total_tokens": total_tokens,
        "steps": total_steps,
        "avg_steps": round(total_steps / total_tasks, 2) if total_tasks else 0.0,
        "latency_sec": total_latency_sec,
        "tasks": results,
    }
    if mode == "p2" and baseline_path.is_file():
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        p1_tokens = int(baseline.get("total_tokens") or 0)
        p1_pass_rate = float(baseline.get("pass_rate") or 0.0)
        reduction = round((1.0 - (total_tokens / p1_tokens)) * 100.0, 2) if p1_tokens > 0 else 0.0
        summary["comparison"] = {
            "p1_total_tokens": p1_tokens,
            "p2_total_tokens": total_tokens,
            "token_reduction_pct": reduction,
            "p1_pass_rate": p1_pass_rate,
            "p2_pass_rate": pass_rate,
        }
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for running the golden benchmark suite."""
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--env-file", type=Path, default=None)
    known, _ = pre.parse_known_args(list(argv) if argv is not None else None)
    load_harness_env(known.env_file)

    default_provider = os.environ.get("HARNESS_PROVIDER", "").strip().lower() or "auto"
    default_model = os.environ.get("HARNESS_MODEL", "").strip() or "gpt-4o-mini"
    default_thinking = os.environ.get("HARNESS_THINKING_LEVEL", "").strip().lower() or None

    parser = argparse.ArgumentParser(description="Run agent-harness benchmark suite")
    parser.add_argument("--env-file", type=Path, default=None)
    parser.add_argument("--mode", choices=["p1", "p2"], default="p1")
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--model", default=default_model)
    parser.add_argument(
        "--provider", choices=["auto", "openai", "gemini"], default=default_provider
    )
    parser.add_argument(
        "--thinking-level",
        choices=["low", "medium", "high"],
        default=default_thinking,
        help="Gemini thinking depth (low, medium, high)",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    out_path = args.out or (
        Path("benchmarks/p2_results.json")
        if args.mode == "p2"
        else Path("benchmarks/p1_baseline.json")
    )

    summary = asyncio.run(
        run_benchmark_suite(
            mode=args.mode,
            live=args.live,
            model=args.model,
            provider=args.provider,
            thinking_level=args.thinking_level,
        )
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    sys.stdout.write(
        f"Benchmark ({summary['mode']}): "
        f"pass_rate={summary['pass_rate'] * 100:.1f}% "
        f"({summary['passed_tasks']}/{summary['total_tasks']}), "
        f"total_tokens={summary['total_tokens']}, "
        f"steps={summary['steps']}, "
        f"latency_sec={summary['latency_sec']:.2f}s -> {out_path}\n"
    )
    return 0 if summary["passed_tasks"] == summary["total_tasks"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
