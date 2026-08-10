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
from collections.abc import Callable

from flowmarshal.domain.process import (
    ProcessOutcome,
    ProcessRequest,
    ProcessResult,
    ProcessRunner,
    ProcessStreamSink,
)
from flowmarshal.processes.encoding import decode_stream
from flowmarshal.processes.executables import resolve_executable
from flowmarshal.processes.tree import terminate_process_tree

__all__ = ["AsyncioProcessRunner"]

logger = logging.getLogger(__name__)

#: Read this much when a provider emits a line longer than asyncio's buffer.
#: Agents do produce enormous single-line JSON payloads.
_OVERLONG_LINE_CHUNK = 256 * 1024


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
                stdin=(
                    asyncio.subprocess.PIPE
                    if request.stdin_payload is not None
                    else asyncio.subprocess.DEVNULL
                ),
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

        payload = request.stdin_payload.encode("utf-8") if request.stdin_payload else None
        communicate = asyncio.ensure_future(process.communicate(payload))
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

    async def stream(self, request: ProcessRequest, sink: ProcessStreamSink) -> ProcessResult:
        """Run a command, handing each output line to ``sink`` as it arrives.

        Used for agent runs, which last minutes: the alternative is a terminal
        that shows nothing until the process ends. Both pipes are read
        concurrently, because a full stderr buffer deadlocks a process that is
        still writing to stdout.
        """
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
                stdin=(
                    asyncio.subprocess.PIPE
                    if request.stdin_payload is not None
                    else asyncio.subprocess.DEVNULL
                ),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            logger.warning("Failed to start %s: %s", resolved.path, exc, exc_info=True)
            return ProcessResult(
                command=command,
                outcome=ProcessOutcome.FAILED_TO_START,
                exit_code=None,
                duration_seconds=time.monotonic() - started,
                detail=f"Could not start {resolved.path}: {exc}",
            )

        sink.on_started(process.pid)
        stdout_lines: list[str] = []
        stderr_lines: list[str] = []

        pump = asyncio.ensure_future(self._pump(process, request, sink, stdout_lines, stderr_lines))
        outcome = ProcessOutcome.COMPLETED
        detail = ""

        try:
            await asyncio.wait_for(asyncio.shield(pump), request.timeout_seconds)
        except TimeoutError:
            killed = await self._terminate(process)
            with contextlib.suppress(Exception):
                await pump
            outcome = ProcessOutcome.TIMED_OUT
            detail = (
                f"Timed out after {request.timeout_seconds:g}s; "
                f"terminated {killed} process(es) in the tree."
            )
            logger.warning("Timeout streaming %s after %ss", command, request.timeout_seconds)
        except asyncio.CancelledError:
            # Ctrl+C during a run. The tree goes first, then the cancellation
            # propagates: an orphaned agent process would keep editing files.
            await self._terminate(process)
            with contextlib.suppress(Exception):
                await pump
            logger.info("Cancelled %s; process tree terminated", command)
            raise

        return ProcessResult(
            command=command,
            outcome=outcome,
            exit_code=process.returncode,
            stdout="\n".join(stdout_lines),
            stderr="\n".join(stderr_lines),
            duration_seconds=time.monotonic() - started,
            detail=detail,
        )

    async def _pump(
        self,
        process: asyncio.subprocess.Process,
        request: ProcessRequest,
        sink: ProcessStreamSink,
        stdout_lines: list[str],
        stderr_lines: list[str],
    ) -> None:
        """Feed stdin, drain both pipes concurrently, then reap the process."""
        if request.stdin_payload is not None and process.stdin is not None:
            process.stdin.write(request.stdin_payload.encode("utf-8"))
            with contextlib.suppress(OSError, BrokenPipeError):
                await process.stdin.drain()
            process.stdin.close()

        await asyncio.gather(
            self._read(process.stdout, sink.on_stdout_line, stdout_lines),
            self._read(process.stderr, sink.on_stderr_line, stderr_lines),
        )
        await process.wait()

    async def _read(
        self,
        stream: asyncio.StreamReader | None,
        emit: Callable[[str], None],
        collected: list[str],
    ) -> None:
        """Read one pipe line by line, tolerating a line longer than the buffer."""
        if stream is None:
            return
        while True:
            try:
                raw = await stream.readline()
            except (ValueError, asyncio.LimitOverrunError):
                # A single line longer than the stream limit. Read what is
                # buffered instead of failing the whole execution.
                raw = await stream.read(_OVERLONG_LINE_CHUNK)
            if not raw:
                return
            line = decode_stream(raw, encoding=self._encoding).rstrip("\r\n")
            collected.append(line)
            emit(line)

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
