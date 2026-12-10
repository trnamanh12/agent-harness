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


async def test_live_index_sync_post_hook_updates_only_edited_file(tmp_path: Path) -> None:
    target = tmp_path / "mod.py"
    target.write_text("def greet() -> str:\n    return 'hi'\n", encoding="utf-8")
    other = tmp_path / "other.py"
    other.write_text("def untouched() -> int:\n    return 1\n", encoding="utf-8")

    class EditWritingExecutor:
        def list_tool_schemas(self) -> list[dict[str, Any]]:
            return []

        async def execute(
            self, name: str, arguments: dict[str, Any], *, cwd: Path | None = None
        ) -> ToolObservation:
            target.write_text(
                "# header\ndef greet(name: str) -> str:\n    return f'hi {name}'\n",
                encoding="utf-8",
            )
            return ToolObservation(tool_call_id="e1", name=name, ok=True, output="Updated")

    hooked = HookedToolExecutor(
        EditWritingExecutor(),
        policy=SecurityPolicy(non_interactive=True),
    )
    obs = await hooked.execute("edit_file", {"path": "mod.py"}, cwd=tmp_path)
    assert obs.ok

    from harness.indexing.repo_map import RepoMapIndex

    with RepoMapIndex(tmp_path / ".agent" / "index.db", root=tmp_path) as index:
        assert index.get_file_symbols("mod.py")[0]["start_line"] == 2
        assert "name: str" in str(index.get_file_symbols("mod.py")[0]["signature"])
        # Untouched file was not parsed by single-file live sync
        assert index.get_file_symbols("other.py") == []
