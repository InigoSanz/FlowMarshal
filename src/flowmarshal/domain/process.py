"""Process execution contracts.

Commands are always argument *lists* (``["git", "status", "--short"]``). A
string command line is never accepted, which removes the whole quoting and
injection surface on Windows.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

__all__ = [
    "ProcessOutcome",
    "ProcessRequest",
    "ProcessResult",
    "ProcessRunner",
    "ProcessStreamSink",
]


class ProcessOutcome(StrEnum):
    """How a process run ended, independently of its exit code."""

    COMPLETED = "completed"
    """The process ran to completion. Inspect ``exit_code`` for success."""

    TIMED_OUT = "timed_out"
    """The timeout elapsed and the process tree was terminated."""

    NOT_FOUND = "not_found"
    """``command[0]`` could not be resolved to an executable on PATH."""

    FAILED_TO_START = "failed_to_start"
    """The executable was resolved but the OS refused to launch it."""


class ProcessRequest(BaseModel):
    """A single external command to execute.

    ``env`` holds *additional* variables only. When ``inherit_env`` is true the
    parent environment is used as a base; FlowMarshal never logs it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    command: list[str] = Field(min_length=1)
    cwd: Path | None = None
    env: dict[str, str] = Field(default_factory=dict)
    inherit_env: bool = True
    timeout_seconds: float | None = Field(default=30.0, gt=0)
    capture_output: bool = True

    stdin_payload: str | None = None
    """Text written to the child's standard input, then closed.

    How a long prompt reaches an agent CLI without going near the command-line
    length limit. ``None`` keeps stdin attached to the null device, which is what
    every phase 1-4 caller wants.
    """

    binary_output: bool = False
    """Keep stdout/stderr as raw bytes instead of decoding them.

    Needed for ``git diff --binary``: decoding a patch and re-encoding it as
    UTF-8 can change its bytes, and a patch whose bytes changed no longer
    applies. When true, :attr:`ProcessResult.stdout` stays empty and
    :attr:`ProcessResult.stdout_bytes` carries the payload.
    """

    @field_validator("command")
    @classmethod
    def _reject_blank_arguments(cls, value: list[str]) -> list[str]:
        if not value[0].strip():
            msg = "command[0] must be a non-empty executable name or path"
            raise ValueError(msg)
        return value

    @property
    def executable(self) -> str:
        """The requested executable name or path."""
        return self.command[0]


@dataclass(frozen=True, slots=True)
class ProcessResult:
    """The outcome of a finished process run."""

    command: tuple[str, ...]
    outcome: ProcessOutcome
    exit_code: int | None
    stdout: str = ""
    stderr: str = ""
    duration_seconds: float = 0.0
    detail: str = ""
    """Human-readable context, used when the process never ran."""

    stdout_bytes: bytes = b""
    """Raw stdout, populated only when ``binary_output`` was requested."""

    stderr_bytes: bytes = b""
    """Raw stderr, populated only when ``binary_output`` was requested."""

    @property
    def succeeded(self) -> bool:
        """True when the process completed with exit code 0."""
        return self.outcome is ProcessOutcome.COMPLETED and self.exit_code == 0

    def first_stdout_line(self) -> str:
        """First non-empty stdout line, useful for ``--version`` probes."""
        return _first_line(self.stdout)

    def first_stderr_line(self) -> str:
        """First non-empty stderr line, useful for error messages."""
        return _first_line(self.stderr)


def _first_line(text: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


@dataclass(frozen=True, slots=True)
class ProcessInvocation:
    """A recorded call, used by test doubles and by future audit logs."""

    command: tuple[str, ...]
    cwd: Path | None = None
    env_keys: tuple[str, ...] = field(default_factory=tuple)
    """Only the *names* of the extra variables. Values are never retained."""


class ProcessStreamSink:
    """Receives a process's output while it is still running.

    Callbacks are synchronous and must stay cheap: they are called from the
    reader loop, so a slow one stalls the process being read. Writers buffer
    rather than flushing per line.
    """

    __slots__ = ()

    def on_started(self, process_id: int | None) -> None:
        """Called once, as soon as the OS reports a live process."""

    def on_stdout_line(self, line: str) -> None:
        """Called for each line of standard output, without its newline."""

    def on_stderr_line(self, line: str) -> None:
        """Called for each line of standard error, without its newline."""


class ProcessRunner:
    """Protocol for every external command execution in FlowMarshal.

    Implemented as an abstract base rather than :class:`typing.Protocol` so the
    single required method is inherited and `isinstance` stays usable in tests.
    CLI commands must never call ``asyncio.create_subprocess_exec`` or
    ``subprocess`` directly; they go through an implementation of this class.
    """

    __slots__ = ()

    async def run(self, request: ProcessRequest) -> ProcessResult:
        """Execute ``request`` and return its result.

        Implementations must not raise on a non-zero exit code, a missing
        executable, or a timeout: those are reported through
        :class:`ProcessOutcome`. ``asyncio.CancelledError`` is the one
        exception that propagates, after the process tree is terminated.
        """
        raise NotImplementedError

    async def stream(self, request: ProcessRequest, sink: ProcessStreamSink) -> ProcessResult:
        """Execute ``request``, reporting output to ``sink`` as it arrives.

        Agent runs last minutes and produce output throughout; waiting for the
        process to end before showing anything would make a managed run feel
        like a hang.

        The default implementation runs the command to completion and then
        replays its output, which keeps every existing runner usable. Runners
        that can genuinely stream override it.
        """
        result = await self.run(request)
        sink.on_started(None)
        for line in result.stdout.splitlines():
            sink.on_stdout_line(line)
        for line in result.stderr.splitlines():
            sink.on_stderr_line(line)
        return result
