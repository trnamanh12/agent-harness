"""Command execution contract."""

from pathlib import Path
from typing import Protocol, runtime_checkable


@runtime_checkable
class CommandRunner(Protocol):
    """Executes a shell command with timeout and process-group isolation."""

    async def run(
        self,
        cmd: str,
        *,
        cwd: Path | None = None,
        timeout: float = 30.0,
    ) -> tuple[int, str, str, bool]:
        """Run cmd and return (exit_code, stdout, stderr, timed_out)."""
        ...
