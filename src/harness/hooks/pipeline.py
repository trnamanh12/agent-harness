"""Pre/Post tool hook pipeline wrapping a ToolExecutor."""

from __future__ import annotations

import inspect
import shlex
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from harness.contracts.runtime import CommandRunner
from harness.core.agent_loop import ToolExecutor
from harness.core.schemas import ToolObservation
from harness.hooks.policy import SecurityPolicy
from harness.indexing.hybrid_search import HybridCodeSearch
from harness.tools.mcp_server import LocalCommandRunner, resolve_workspace_path

ApprovalCallback = Callable[[str, dict[str, Any], str], bool]
PostEditSyncHook = Callable[[Path, Path], Awaitable[None] | None]


def default_deny_callback(tool_name: str, arguments: dict[str, Any], reason: str) -> bool:
    """Fail-closed default callback when no interactive prompt is wired."""
    return False


def default_index_sync_hook(target: Path, base_cwd: Path) -> None:
    """Re-parse and re-embed a single edited Python file into .agent/index.db."""
    if target.suffix != ".py" or not target.is_file():
        return
    with HybridCodeSearch(base_cwd / ".agent" / "index.db", root=base_cwd) as searcher:
        searcher.index_file(target, root=base_cwd)


class HookedToolExecutor:
    """Applies SecurityPolicy pre-hooks and Ruff + Live Index Sync post-hooks."""

    def __init__(
        self,
        inner: ToolExecutor,
        *,
        policy: SecurityPolicy | None = None,
        approval_callback: ApprovalCallback | None = None,
        runner: CommandRunner | None = None,
        post_edit_sync: PostEditSyncHook | None = None,
    ) -> None:
        self.inner = inner
        self.policy = policy or SecurityPolicy(non_interactive=False)
        self.approval_callback = approval_callback or default_deny_callback
        self.runner: CommandRunner = runner or LocalCommandRunner()
        self.post_edit_sync: PostEditSyncHook = post_edit_sync or default_index_sync_hook

    def list_tool_schemas(self) -> list[dict[str, Any]]:
        return self.inner.list_tool_schemas()

    async def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        cwd: Path | None = None,
    ) -> ToolObservation:
        decision = self.policy.evaluate(name, arguments, cwd=cwd)
        if decision.action == "deny":
            return ToolObservation(
                tool_call_id="hook",
                name=name,
                ok=False,
                output="",
                error=f"Blocked by security policy: {decision.reason}",
            )
        if decision.action == "ask":
            approved = self.approval_callback(name, arguments, decision.reason)
            if not approved:
                return ToolObservation(
                    tool_call_id="hook",
                    name=name,
                    ok=False,
                    output="",
                    error=f"Denied by user: {decision.reason}",
                )

        obs = await self.inner.execute(name, arguments, cwd=cwd)
        if obs.ok and name in {"edit_file", "rewrite_function", "write_file"}:
            await self._run_ruff_post_hook(arguments, cwd=cwd, obs=obs)
            await self._run_live_index_sync(arguments, cwd=cwd)
        return obs

    async def _run_live_index_sync(
        self,
        arguments: dict[str, Any],
        *,
        cwd: Path | None,
    ) -> None:
        raw_path = str(arguments.get("path") or "")
        if not raw_path.endswith(".py"):
            return
        base = (cwd or Path.cwd()).resolve()
        target = resolve_workspace_path(raw_path, base)
        result = self.post_edit_sync(target, base)
        if inspect.isawaitable(result):
            await result

    async def _run_ruff_post_hook(
        self,
        arguments: dict[str, Any],
        *,
        cwd: Path | None,
        obs: ToolObservation,
    ) -> None:
        raw_path = str(arguments.get("path") or "")
        if not raw_path.endswith(".py"):
            return
        base = cwd or Path.cwd()
        target = resolve_workspace_path(raw_path, base)
        if not target.is_file():
            return
        quoted = shlex.quote(str(target))
        py = shlex.quote(sys.executable)
        await self.runner.run(f"{py} -m ruff format {quoted}", cwd=base, timeout=15.0)
        code, out, err, _ = await self.runner.run(
            f"{py} -m ruff check {quoted}", cwd=base, timeout=15.0
        )
        if code != 0 and (out or err):
            obs.output = f"{obs.output}\n[ruff check]\n{out}{err}".strip()
