"""Unit tests for AST rewrite_function and TieredEditExecutor."""

from pathlib import Path
from typing import Any

import pytest

from harness.core.schemas import ToolObservation
from harness.resilience.edit_fallback import TieredEditExecutor, rewrite_function


def test_rewrite_function_replaces_ast_span_and_rejects_bad_syntax(tmp_path: Path) -> None:
    target = tmp_path / "mod.py"
    target.write_text(
        "def keep():\n    return 1\n\ndef fix_me(x):\n    return x - 1\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="invalid Python syntax"):
        rewrite_function(target, "fix_me", "def fix_me(x:\n")

    msg = rewrite_function(target, "fix_me", "def fix_me(x):\n    return x + 1")
    assert "Rewrote function 'fix_me'" in msg
    assert target.read_text(encoding="utf-8") == (
        "def keep():\n    return 1\n\ndef fix_me(x):\n    return x + 1\n"
    )


async def test_tiered_edit_executor_falls_back_on_mismatch(tmp_path: Path) -> None:
    target = tmp_path / "mod.py"
    target.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")

    class FailingEditInner:
        def list_tool_schemas(self) -> list[dict[str, Any]]:
            return []

        async def execute(
            self, name: str, arguments: dict[str, Any], *, cwd: Path | None = None
        ) -> ToolObservation:
            return ToolObservation(
                tool_call_id="1", name=name, ok=False, error="expected_text mismatch"
            )

    tiered = TieredEditExecutor(FailingEditInner())
    obs = await tiered.execute(
        "edit_file",
        {
            "path": "mod.py",
            "start_line": 1,
            "end_line": 2,
            "expected_text": "stale",
            "new_text": "def add(a, b):\n    return a + b",
            "function_name": "add",
        },
        cwd=tmp_path,
    )
    assert obs.ok
    assert "AST fallback" in obs.output
    assert "return a + b" in target.read_text(encoding="utf-8")
