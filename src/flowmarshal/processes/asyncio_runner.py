"""The single place in FlowMarshal where an external process is actually started.

Every other module goes through :class:`~flowmarshal.domain.process.ProcessRunner`.
See ADR-0004 for the rationale.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time

from flowmarshal.domain.process import (
    ProcessOutcome,
    ProcessRequest,
    ProcessResult,
    ProcessRunner,
)
from flowmarshal.processes.encoding import decode_stream
from flowmarshal.processes.executables import resolve_executable
from flowmarshal.processes.tree import terminate_process_tree

__all__ = ["AsyncioProcessRunner"]

logger = logging.getLogger(__name__)


class AsyncioProcessRunner(ProcessRunner):
    """Run commands with ``asyncio.create_subprocess_exec``.

    The argument list is passed through untouched apart from replacing
    ``command[0]`` with its resolved absolute path. No shell is involved, so
    spaces, ``&`` and ``%`` in paths or arguments are inert.
    """

    __slots__ = ("_encoding", "_kill_grace_seconds")

    def __init__(self, *, encoding: str | None = None, kill_grace_seconds: float = 3.0) -> None:
        """
        Args:
            encoding: Forced decoding for captured output. ``None`` auto-detects.
            kill_grace_seconds: Delay between terminate and kill on cleanup.
        """
        self._encoding = encoding
        self._kill_grace_seconds = kill_grace_seconds

    async def run(self, request: ProcessRequest) -> ProcessResult:
        command = tuple(request.command)
        resolved = resolve_executable(request.executable)
        if resolved is None:
            return ProcessResult(
                command=command,
                outcome=ProcessOutcome.NOT_FOUND,
                exit_code=None,
                detail=(
                    f"Executable {request.executable!r} was not found on PATH. "
                    f"Install it, or set an explicit path in your FlowMarshal configuration."
                ),
            )

        argv = [str(resolved.path), *request.command[1:]]
        started = time.monotonic()

        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                cwd=self._resolve_cwd(request),
                env=self._build_environment(request),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE if request.capture_output else None,
                stderr=asyncio.subprocess.PIPE if request.capture_output else None,
            )
        except OSError as exc:
            logger.warning(
                "Failed to start %s (cwd=%s): %s", resolved.path, request.cwd, exc, exc_info=True
            )
            return ProcessResult(
                command=command,
                outcome=ProcessOutcome.FAILED_TO_START,
                exit_code=None,
                duration_seconds=time.monotonic() - started,
                detail=f"Could not start {resolved.path}: {exc}",
            )

        communicate = asyncio.ensure_future(process.communicate())
        outcome = ProcessOutcome.COMPLETED
        detail = ""

        try:
            stdout_raw, stderr_raw = await asyncio.wait_for(
                asyncio.shield(communicate), request.timeout_seconds
            )
        except TimeoutError:
            # shield() kept `communicate` alive, so after killing the tree it
            # resolves with whatever output was produced before the timeout.
            killed = await self._terminate(process)
            stdout_raw, stderr_raw = await communicate
            outcome = ProcessOutcome.TIMED_OUT
            detail = (
                f"Timed out after {request.timeout_seconds:g}s; "
                f"terminated {killed} process(es) in the tree."
            )
            logger.warning("Timeout running %s after %ss", command, request.timeout_seconds)
        except asyncio.CancelledError:
            await self._terminate(process)
            with contextlib.suppress(Exception):
                await communicate
            logger.info("Cancelled %s; process tree terminated", command)
            raise

        if request.binary_output:
            # Deliberately not decoded: see ProcessRequest.binary_output.
            return ProcessResult(
                command=command,
                outcome=outcome,
                exit_code=process.returncode,
                duration_seconds=time.monotonic() - started,
                detail=detail,
                stdout_bytes=stdout_raw or b"",
                stderr_bytes=stderr_raw or b"",
            )

        return ProcessResult(
            command=command,
            outcome=outcome,
            exit_code=process.returncode,
            stdout=decode_stream(stdout_raw, encoding=self._encoding),
            stderr=decode_stream(stderr_raw, encoding=self._encoding),
            duration_seconds=time.monotonic() - started,
            detail=detail,
        )

    async def _terminate(self, process: asyncio.subprocess.Process) -> int:
        """Kill the process tree off the event loop thread."""
        return await asyncio.to_thread(
            terminate_process_tree, process.pid, grace_seconds=self._kill_grace_seconds
        )

    @staticmethod
    def _resolve_cwd(request: ProcessRequest) -> str | None:
        if request.cwd is None:
            return None
        return str(request.cwd)

    @staticmethod
    def _build_environment(request: ProcessRequest) -> dict[str, str] | None:
        """Compose the child environment.

        Returns ``None`` (meaning "inherit as-is") when there is nothing to add,
        which keeps the common case allocation-free. Values are never logged.
        """
        if not request.env:
            return None if request.inherit_env else {}

        base: dict[str, str] = dict(os.environ) if request.inherit_env else {}
        base.update(request.env)
        # Only the names, never the values.
        logger.debug("Overriding environment variables: %s", sorted(request.env))
        return base
