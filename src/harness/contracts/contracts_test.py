"""Contract conformance and size-invariant tests."""

from pathlib import Path
from typing import Any

from harness.contracts.agent import AgentExecutor
from harness.contracts.context import ContextProvider
from harness.contracts.runtime import CommandRunner
from harness.contracts.telemetry import EventSink
from harness.core.context import SimpleContextProvider
from harness.core.telemetry import JsonlEventSink

CONTRACTS_DIR = Path(__file__).parent


def test_contract_files_stay_under_30_lines() -> None:
    for name in ("runtime.py", "context.py", "telemetry.py", "agent.py"):
        lines = (CONTRACTS_DIR / name).read_text(encoding="utf-8").splitlines()
        assert len(lines) <= 30, f"{name} has {len(lines)} lines (> 30)"


def test_core_adapters_conform_to_protocols(tmp_path: Path) -> None:
    sink = JsonlEventSink(tmp_path / "run.jsonl")
    try:
        assert isinstance(sink, EventSink)
    finally:
        sink.close()

    ctx = SimpleContextProvider()
    assert isinstance(ctx, ContextProvider)


def test_runtime_and_agent_protocols_are_checkable() -> None:
    class DummyRunner:
        async def run(
            self, cmd: str, *, cwd: Path | None = None, timeout: float = 30.0
        ) -> tuple[int, str, str, bool]:
            return (0, "", "", False)

    class DummyAgent:
        async def run(self, goal: str, *, cwd: Path | None = None) -> dict[str, Any]:
            return {"status": "completed"}

    assert isinstance(DummyRunner(), CommandRunner)
    assert isinstance(DummyAgent(), AgentExecutor)
