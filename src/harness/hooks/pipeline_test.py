"""Unit tests for HookedToolExecutor."""

from pathlib import Path
from typing import Any

from harness.core.schemas import ToolObservation
from harness.hooks.pipeline import HookedToolExecutor
from harness.hooks.policy import SecurityPolicy


class RecordingExecutor:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def list_tool_schemas(self) -> list[dict[str, Any]]:
        return []

    async def execute(
        self, name: str, arguments: dict[str, Any], *, cwd: Path | None = None
    ) -> ToolObservation:
        self.calls.append((name, arguments))
        return ToolObservation(tool_call_id="1", name=name, ok=True, output="ok")


async def test_hook_blocks_denied_and_respects_ask_callback(tmp_path: Path) -> None:
    inner = RecordingExecutor()
    hooked = HookedToolExecutor(
        inner,
        policy=SecurityPolicy(non_interactive=False),
        approval_callback=lambda name, args, reason: False,
    )
    denied = await hooked.execute("read_file", {"path": ".env"}, cwd=tmp_path)
    assert not denied.ok
    assert "security policy" in (denied.error or "").lower()

    user_denied = await hooked.execute("edit_file", {"path": "a.py"}, cwd=tmp_path)
    assert not user_denied.ok
    assert "Denied by user" in (user_denied.error or "")
    assert inner.calls == []
