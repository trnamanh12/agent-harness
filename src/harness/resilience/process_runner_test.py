"""Unit tests for ProcessGroupRunner."""

from pathlib import Path

from harness.contracts.runtime import CommandRunner
from harness.resilience.process_runner import ProcessGroupRunner


async def test_process_group_runner_conforms_and_times_out(tmp_path: Path) -> None:
    runner = ProcessGroupRunner()
    assert isinstance(runner, CommandRunner)

    code, out, _, timed_out = await runner.run("echo ok", cwd=tmp_path, timeout=5.0)
    assert code == 0
    assert "ok" in out
    assert not timed_out

    code, _, _, timed_out = await runner.run("sleep 10", cwd=tmp_path, timeout=0.1)
    assert timed_out is True
    assert code == -1
