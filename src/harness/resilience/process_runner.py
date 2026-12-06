"""Process-group isolated CommandRunner preventing orphan child processes."""

from __future__ import annotations

import asyncio
import os
import signal
from pathlib import Path


class ProcessGroupRunner:
    """Executes shell commands in a new session and kills the entire process group on timeout."""

    async def run(
        self,
        cmd: str,
        *,
        cwd: Path | None = None,
        timeout: float = 30.0,
    ) -> tuple[int, str, str, bool]:
        proc = await asyncio.create_subprocess_shell(
            cmd,
            cwd=str(cwd) if cwd else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            return (
                proc.returncode if proc.returncode is not None else -1,
                stdout_b.decode("utf-8", errors="replace"),
                stderr_b.decode("utf-8", errors="replace"),
                False,
            )
        except TimeoutError:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            stdout_b, stderr_b = await proc.communicate()
            return (
                -1,
                stdout_b.decode("utf-8", errors="replace"),
                stderr_b.decode("utf-8", errors="replace"),
                True,
            )
