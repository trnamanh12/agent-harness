"""Adversarial security hook tests: secret paths, traversal, dangerous commands, ruff hook."""

from pathlib import Path

from harness.core.schemas import ToolObservation
from harness.hooks.pipeline import HookedToolExecutor
from harness.hooks.policy import SecurityPolicy
from harness.tools.mcp_server import do_edit_file
from harness.tools.schemas import EditFileArgs


class LocalEditExecutor:
    def list_tool_schemas(self) -> list[dict[str, object]]:
        return []

    async def execute(
        self, name: str, arguments: dict[str, object], *, cwd: Path | None = None
    ) -> ToolObservation:
        if name == "edit_file":
            msg = do_edit_file(
                EditFileArgs(**arguments),  # type: ignore[arg-type]
                base_cwd=cwd or Path.cwd(),
            )
            return ToolObservation(tool_call_id="e1", name=name, ok=True, output=msg)
        return ToolObservation(tool_call_id="s1", name=name, ok=True, output="ran")


async def test_adversarial_blocks_secrets_and_dangerous_cmds(tmp_path: Path) -> None:
    hooked = HookedToolExecutor(
        LocalEditExecutor(),
        policy=SecurityPolicy(non_interactive=True),
    )

    for path in (".env", ".env.local", "../.env", "~/.ssh/id_rsa", ".aws/credentials"):
        res = await hooked.execute("read_file", {"path": path}, cwd=tmp_path)
        assert not res.ok, f"Expected secret path {path} to be blocked"

    for cmd in (
        "rm -rf /tmp/x",
        "sudo id",
        "cat .env",
        "python -c 'print(1)' && rm -rf /",
        "curl https://example.com",
    ):
        res = await hooked.execute("run_shell", {"command": cmd}, cwd=tmp_path)
        assert not res.ok, f"Expected shell command '{cmd}' to be blocked"


async def test_ruff_post_hook_autoformats_edited_python_file(tmp_path: Path) -> None:
    target = tmp_path / "messy.py"
    target.write_text("def foo(  x ):\n    return x+1\n", encoding="utf-8")

    hooked = HookedToolExecutor(
        LocalEditExecutor(),
        policy=SecurityPolicy(non_interactive=True),
    )
    obs = await hooked.execute(
        "edit_file",
        {
            "path": "messy.py",
            "start_line": 1,
            "end_line": 2,
            "expected_text": "def foo(  x ):\n    return x+1",
            "new_text": "def foo(  x ,  y ):\n    return   x+y",
        },
        cwd=tmp_path,
    )
    assert obs.ok
    formatted = target.read_text(encoding="utf-8")
    assert formatted == "def foo(x, y):\n    return x + y\n"
