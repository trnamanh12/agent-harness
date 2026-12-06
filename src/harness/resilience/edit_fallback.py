"""AST-based whole-function rewrite fallback for line-drift edit failures."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

from harness.core.agent_loop import ToolExecutor
from harness.core.schemas import ToolObservation
from harness.tools.mcp_server import atomic_write_text, resolve_workspace_path


def rewrite_function(path: Path, function_name: str, new_code: str) -> str:
    """Replace a top-level or nested Python function by AST span after syntax validation."""
    if not path.is_file():
        raise FileNotFoundError(f"File not found: {path}")
    try:
        ast.parse(new_code)
    except SyntaxError as exc:
        raise ValueError(f"Replacement code has invalid Python syntax: {exc}") from exc

    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    target_node: ast.FunctionDef | ast.AsyncFunctionDef | None = None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == function_name:
            target_node = node
            break

    if target_node is None or target_node.end_lineno is None:
        raise ValueError(f"Function '{function_name}' not found in {path}")

    start_line = target_node.lineno
    if target_node.decorator_list:
        start_line = min(d.lineno for d in target_node.decorator_list)
    end_line = target_node.end_lineno

    had_trailing_nl = source.endswith("\n")
    lines = source.splitlines()
    replacement_lines = new_code.splitlines()
    updated_lines = [*lines[: start_line - 1], *replacement_lines, *lines[end_line:]]
    updated_text = "\n".join(updated_lines)
    if had_trailing_nl and updated_text:
        updated_text += "\n"
    atomic_write_text(path, updated_text)
    return f"Rewrote function '{function_name}' in {path} (lines {start_line}-{end_line})."


class TieredEditExecutor:
    """Falls back to AST rewrite_function when edit_file fails with line/text drift."""

    def __init__(self, inner: ToolExecutor) -> None:
        self.inner = inner

    def list_tool_schemas(self) -> list[dict[str, Any]]:
        return self.inner.list_tool_schemas()

    async def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        cwd: Path | None = None,
    ) -> ToolObservation:
        if name == "rewrite_function":
            base = cwd or Path.cwd()
            target = resolve_workspace_path(str(arguments["path"]), base)
            try:
                msg = rewrite_function(
                    target,
                    str(arguments["function_name"]),
                    str(arguments["new_code"]),
                )
                return ToolObservation(tool_call_id="ast", name=name, ok=True, output=msg)
            except Exception as exc:
                return ToolObservation(tool_call_id="ast", name=name, ok=False, error=str(exc))

        obs = await self.inner.execute(name, arguments, cwd=cwd)
        if not obs.ok and name == "edit_file" and arguments.get("function_name"):
            err_text = (obs.error or "").lower()
            if "mismatch" in err_text or "exceeds file length" in err_text:
                base = cwd or Path.cwd()
                target = resolve_workspace_path(str(arguments["path"]), base)
                try:
                    msg = rewrite_function(
                        target,
                        str(arguments["function_name"]),
                        str(arguments["new_text"]),
                    )
                    return ToolObservation(
                        tool_call_id=obs.tool_call_id,
                        name=name,
                        ok=True,
                        output=f"[AST fallback] {msg}",
                    )
                except Exception as exc:
                    return ToolObservation(
                        tool_call_id=obs.tool_call_id,
                        name=name,
                        ok=False,
                        error=f"{obs.error}; AST fallback failed: {exc}",
                    )
        return obs
