"""In-memory :class:`ProcessRunner` for tests.

Lets the whole stack (agents, git client, doctor) be exercised without ever
launching ``claude``, ``codex``, ``agent`` or ``agy``, so the suite is
deterministic and consumes no agent quota.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field

from flowmarshal.domain.process import (
    ProcessInvocation,
    ProcessOutcome,
    ProcessRequest,
    ProcessResult,
    ProcessRunner,
    ProcessStreamSink,
)

__all__ = ["FakeProcessRunner", "ScriptedStream"]

#: Long enough to outlast any test timeout without being an infinite loop.
_FOREVER = 3600.0


@dataclass(frozen=True, slots=True)
class ScriptedStream:
    """Output a fake process produces, line by line.

    Enough to exercise everything phase 5 needs from a real agent - streamed
    events, a slow process two others overtake, a hang that trips the timeout -
    without launching one.
    """

    stdout_lines: tuple[str, ...] = ()
    stderr_lines: tuple[str, ...] = ()
    exit_code: int = 0
    outcome: ProcessOutcome = ProcessOutcome.COMPLETED
    detail: str = ""
    process_id: int = 4242
    line_delay: float = 0.0
    """Seconds between lines. Lets a test order two concurrent executions."""

    hangs: bool = False
    """Never finishes on its own, so the caller's timeout or cancel decides."""

    stdout_bytes: bytes = b""
    stderr_bytes: bytes = b""
    env_keys: tuple[str, ...] = field(default_factory=tuple)

    def to_result(self, command: tuple[str, ...]) -> ProcessResult:
        """The batch-mode equivalent of this stream."""
        return ProcessResult(
            command=command,
            outcome=self.outcome,
            exit_code=self.exit_code if self.outcome is ProcessOutcome.COMPLETED else None,
            stdout="\n".join(self.stdout_lines),
            stderr="\n".join(self.stderr_lines),
            detail=self.detail,
            stdout_bytes=self.stdout_bytes,
            stderr_bytes=self.stderr_bytes,
        )


class FakeProcessRunner(ProcessRunner):
    """Replays canned results and records what was asked of it.

    Lookup order for a command:

    1. an exactly registered argument list;
    2. the longest registered *prefix* (so ``["git"]`` can answer every git
       subcommand that was not registered explicitly);
    3. the configured default;
    4. a ``NOT_FOUND`` result.
    """

    __slots__ = ("_default", "_invocations", "_responses", "_started", "_stdin", "_streams")

    def __init__(self, *, default: ProcessResult | None = None) -> None:
        self._responses: dict[tuple[str, ...], ProcessResult] = {}
        self._streams: dict[tuple[str, ...], ScriptedStream] = {}
        self._invocations: list[ProcessInvocation] = []
        self._stdin: list[str | None] = []
        self._started: list[int] = []
        self._default = default

    def register(
        self,
        command: Sequence[str],
        *,
        stdout: str = "",
        stderr: str = "",
        stdout_bytes: bytes = b"",
        stderr_bytes: bytes = b"",
        exit_code: int = 0,
        outcome: ProcessOutcome = ProcessOutcome.COMPLETED,
        detail: str = "",
    ) -> None:
        """Register the result for a command or command prefix.

        ``stdout_bytes`` mirrors the runner's ``binary_output`` mode, used by
        the git diff capture.
        """
        key = tuple(command)
        self._responses[key] = ProcessResult(
            command=key,
            outcome=outcome,
            exit_code=exit_code if outcome is ProcessOutcome.COMPLETED else None,
            stdout=stdout,
            stderr=stderr,
            detail=detail,
            stdout_bytes=stdout_bytes,
            stderr_bytes=stderr_bytes,
        )

    def register_stream(self, command: Sequence[str], stream: ScriptedStream) -> None:
        """Register scripted streaming output for a command or command prefix."""
        key = tuple(command)
        self._streams[key] = stream
        self._responses[key] = stream.to_result(key)

    def register_missing(self, executable: str) -> None:
        """Make every command starting with ``executable`` resolve to NOT_FOUND."""
        self.register(
            [executable],
            outcome=ProcessOutcome.NOT_FOUND,
            detail=f"Executable {executable!r} was not found on PATH.",
        )

    async def run(self, request: ProcessRequest) -> ProcessResult:
        command = tuple(request.command)
        self._record(request)

        match = self._lookup(command)
        if match is None:
            return ProcessResult(
                command=command,
                outcome=ProcessOutcome.NOT_FOUND,
                exit_code=None,
                detail=f"FakeProcessRunner has no response registered for {list(command)}.",
            )

        # Report the command that was actually requested, not the registered key.
        return ProcessResult(
            command=command,
            outcome=match.outcome,
            exit_code=match.exit_code,
            stdout=match.stdout,
            stderr=match.stderr,
            detail=match.detail,
            stdout_bytes=match.stdout_bytes,
            stderr_bytes=match.stderr_bytes,
        )

    async def stream(self, request: ProcessRequest, sink: ProcessStreamSink) -> ProcessResult:
        """Replay a scripted stream, honouring delays, timeouts and cancellation.

        Falls back to the base implementation when the command has no script, so
        a test that only cares about the result does not have to write one.
        """
        command = tuple(request.command)
        script = self._lookup_stream(command)
        if script is None:
            return await super().stream(request, sink)

        self._record(request)
        sink.on_started(script.process_id)
        self._started.append(script.process_id)

        stdout: list[str] = []
        stderr: list[str] = []
        try:
            for line in script.stdout_lines:
                if script.line_delay:
                    await asyncio.sleep(script.line_delay)
                stdout.append(line)
                sink.on_stdout_line(line)
            for line in script.stderr_lines:
                stderr.append(line)
                sink.on_stderr_line(line)

            if script.hangs:
                # Waits forever on purpose: whoever called stream() decides how
                # this ends, through its timeout or a cancellation.
                await asyncio.sleep(_FOREVER)
        except asyncio.CancelledError:
            raise

        return ProcessResult(
            command=command,
            outcome=script.outcome,
            exit_code=script.exit_code if script.outcome is ProcessOutcome.COMPLETED else None,
            stdout="\n".join(stdout),
            stderr="\n".join(stderr),
            detail=script.detail,
        )

    def _record(self, request: ProcessRequest) -> None:
        self._invocations.append(
            ProcessInvocation(
                command=tuple(request.command),
                cwd=request.cwd,
                env_keys=tuple(sorted(request.env)),
            )
        )
        self._stdin.append(request.stdin_payload)

    def _lookup(self, command: tuple[str, ...]) -> ProcessResult | None:
        for length in range(len(command), 0, -1):
            found = self._responses.get(command[:length])
            if found is not None:
                return found
        return self._default

    def _lookup_stream(self, command: tuple[str, ...]) -> ScriptedStream | None:
        for length in range(len(command), 0, -1):
            found = self._streams.get(command[:length])
            if found is not None:
                return found
        return None

    @property
    def invocations(self) -> tuple[ProcessInvocation, ...]:
        """Every request received, in order."""
        return tuple(self._invocations)

    @property
    def commands(self) -> tuple[tuple[str, ...], ...]:
        """Just the argument lists received, in order."""
        return tuple(invocation.command for invocation in self._invocations)

    @property
    def stdin_payloads(self) -> tuple[str | None, ...]:
        """What was written to each process's standard input, in order.

        Kept only by the test double: the real runner never retains a prompt,
        and :class:`ProcessInvocation` deliberately has nowhere to put one.
        """
        return tuple(self._stdin)

    @property
    def started_process_ids(self) -> tuple[int, ...]:
        """Process ids reported to sinks, in order."""
        return tuple(self._started)
