"""In-memory :class:`ProcessRunner` for tests.

Lets the whole stack (agents, git client, doctor) be exercised without ever
launching ``claude``, ``codex``, ``agent`` or ``agy``, so the suite is
deterministic and consumes no agent quota.
"""

from __future__ import annotations

from collections.abc import Sequence

from flowmarshal.domain.process import (
    ProcessInvocation,
    ProcessOutcome,
    ProcessRequest,
    ProcessResult,
    ProcessRunner,
)

__all__ = ["FakeProcessRunner"]


class FakeProcessRunner(ProcessRunner):
    """Replays canned results and records what was asked of it.

    Lookup order for a command:

    1. an exactly registered argument list;
    2. the longest registered *prefix* (so ``["git"]`` can answer every git
       subcommand that was not registered explicitly);
    3. the configured default;
    4. a ``NOT_FOUND`` result.
    """

    __slots__ = ("_default", "_invocations", "_responses")

    def __init__(self, *, default: ProcessResult | None = None) -> None:
        self._responses: dict[tuple[str, ...], ProcessResult] = {}
        self._invocations: list[ProcessInvocation] = []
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

    def register_missing(self, executable: str) -> None:
        """Make every command starting with ``executable`` resolve to NOT_FOUND."""
        self.register(
            [executable],
            outcome=ProcessOutcome.NOT_FOUND,
            detail=f"Executable {executable!r} was not found on PATH.",
        )

    async def run(self, request: ProcessRequest) -> ProcessResult:
        command = tuple(request.command)
        self._invocations.append(
            ProcessInvocation(
                command=command,
                cwd=request.cwd,
                env_keys=tuple(sorted(request.env)),
            )
        )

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

    def _lookup(self, command: tuple[str, ...]) -> ProcessResult | None:
        for length in range(len(command), 0, -1):
            found = self._responses.get(command[:length])
            if found is not None:
                return found
        return self._default

    @property
    def invocations(self) -> tuple[ProcessInvocation, ...]:
        """Every request received, in order."""
        return tuple(self._invocations)

    @property
    def commands(self) -> tuple[tuple[str, ...], ...]:
        """Just the argument lists received, in order."""
        return tuple(invocation.command for invocation in self._invocations)
