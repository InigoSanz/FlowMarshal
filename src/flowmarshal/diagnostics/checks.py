"""Concrete diagnostics.

Every check answers one question and degrades to a status instead of raising.
``flowmarshal doctor`` exists to describe a partially installed machine, so a
missing tool is the normal case, not an exception.
"""

from __future__ import annotations

import platform
import sys
from pathlib import Path

from flowmarshal.agents.base import ExecutableResolver
from flowmarshal.diagnostics.context import DiagnosticContext
from flowmarshal.domain.agents import AgentAdapter, AgentProbeStatus
from flowmarshal.domain.diagnostics import CheckResult, CheckStatus, DiagnosticCheck
from flowmarshal.domain.process import ProcessOutcome, ProcessRequest
from flowmarshal.processes.executables import resolve_executable

__all__ = [
    "AgentCheck",
    "DockerComposeCheck",
    "ExecutableCheck",
    "GitBranchCheck",
    "GitPendingChangesCheck",
    "GitRemoteCheck",
    "GitRepositoryCheck",
    "OperatingSystemCheck",
    "PtyHostCheck",
    "PythonVersionCheck",
    "WorkingDirectoryCheck",
]

#: FlowMarshal targets this interpreter version (see ADR-0001 and ADR-0004).
MINIMUM_PYTHON = (3, 13)


class BaseCheck(DiagnosticCheck):
    """Carries the display name so subclasses only implement :meth:`run`."""

    __slots__ = ("_name",)

    def __init__(self, name: str) -> None:
        self._name = name

    @property
    def name(self) -> str:
        return self._name


class OperatingSystemCheck(BaseCheck):
    """Reports the host OS. Windows is the supported target."""

    __slots__ = ()

    def __init__(self) -> None:
        super().__init__("Operating System")

    async def run(self) -> CheckResult:
        detail = f"{platform.system()} {platform.release()} ({platform.machine()})"
        if platform.system() != "Windows":
            return CheckResult(
                self.name,
                CheckStatus.WARNING,
                f"{detail} - FlowMarshal targets Windows; other platforms are untested.",
            )
        return CheckResult(self.name, CheckStatus.OK, detail)


class PythonVersionCheck(BaseCheck):
    """Reports the running interpreter version."""

    __slots__ = ()

    def __init__(self) -> None:
        super().__init__("Python")

    async def run(self) -> CheckResult:
        version = platform.python_version()
        if sys.version_info[:2] < MINIMUM_PYTHON:
            required = ".".join(str(part) for part in MINIMUM_PYTHON)
            return CheckResult(
                self.name,
                CheckStatus.WARNING,
                f"{version} - FlowMarshal requires Python {required} or newer.",
            )
        return CheckResult(self.name, CheckStatus.OK, version)


class WorkingDirectoryCheck(BaseCheck):
    """Reports where FlowMarshal is running, spaces and accents included."""

    __slots__ = ("_cwd",)

    def __init__(self, cwd: Path) -> None:
        super().__init__("Working Directory")
        self._cwd = cwd

    async def run(self) -> CheckResult:
        return CheckResult(self.name, CheckStatus.INFO, str(self._cwd))


class ExecutableCheck(BaseCheck):
    """Resolves a command on PATH and, when possible, queries its version."""

    __slots__ = ("_context", "_executable", "_resolver", "_timeout_seconds", "_version_args")

    def __init__(
        self,
        name: str,
        executable: str,
        context: DiagnosticContext,
        *,
        version_args: tuple[str, ...] = ("--version",),
        resolver: ExecutableResolver = resolve_executable,
        timeout_seconds: float = 15.0,
    ) -> None:
        super().__init__(name)
        self._executable = executable
        self._context = context
        self._version_args = version_args
        self._resolver = resolver
        self._timeout_seconds = timeout_seconds

    async def run(self) -> CheckResult:
        resolved = self._resolver(self._executable)
        if resolved is None:
            return CheckResult(
                self.name,
                CheckStatus.NOT_FOUND,
                f"{self._executable!r} is not on PATH.",
            )

        if not self._version_args:
            return CheckResult(self.name, CheckStatus.OK, str(resolved.path))

        result = await self._context.runner.run(
            ProcessRequest(
                command=[self._executable, *self._version_args],
                timeout_seconds=self._timeout_seconds,
            )
        )
        if result.outcome is ProcessOutcome.NOT_FOUND:
            return CheckResult(self.name, CheckStatus.NOT_FOUND, result.detail)
        if result.succeeded:
            return CheckResult(self.name, CheckStatus.OK, result.first_stdout_line())
        return CheckResult(
            self.name,
            CheckStatus.OK,
            f"found at {resolved.path} (version query failed: {result.outcome.value})",
        )


class DockerComposeCheck(BaseCheck):
    """Checks the Compose v2 plugin, which is a subcommand rather than a binary."""

    __slots__ = ("_context", "_executable", "_resolver", "_timeout_seconds")

    def __init__(
        self,
        context: DiagnosticContext,
        *,
        executable: str = "docker",
        resolver: ExecutableResolver = resolve_executable,
        timeout_seconds: float = 20.0,
    ) -> None:
        super().__init__("Docker Compose")
        self._context = context
        self._executable = executable
        self._resolver = resolver
        self._timeout_seconds = timeout_seconds

    async def run(self) -> CheckResult:
        if self._resolver(self._executable) is None:
            return CheckResult(
                self.name,
                CheckStatus.NOT_FOUND,
                f"{self._executable!r} is not on PATH, so Compose cannot be checked.",
            )

        result = await self._context.runner.run(
            ProcessRequest(
                command=[self._executable, "compose", "version"],
                timeout_seconds=self._timeout_seconds,
            )
        )
        if result.succeeded:
            return CheckResult(self.name, CheckStatus.OK, result.first_stdout_line())
        if result.outcome is ProcessOutcome.TIMED_OUT:
            return CheckResult(self.name, CheckStatus.WARNING, result.detail)
        return CheckResult(
            self.name,
            CheckStatus.NOT_FOUND,
            result.first_stderr_line() or "'docker compose version' failed.",
        )


class AgentCheck(BaseCheck):
    """Reports one agent CLI through its adapter, so configuration is honoured."""

    __slots__ = ("_adapter",)

    def __init__(self, adapter: AgentAdapter) -> None:
        super().__init__(adapter.display_name)
        self._adapter = adapter

    async def run(self) -> CheckResult:
        probe = await self._adapter.probe()
        status = {
            AgentProbeStatus.AVAILABLE: CheckStatus.OK,
            AgentProbeStatus.NOT_FOUND: CheckStatus.NOT_FOUND,
            AgentProbeStatus.DISABLED: CheckStatus.INFO,
            AgentProbeStatus.ERROR: CheckStatus.ERROR,
        }[probe.status]
        detail = probe.version or probe.detail
        return CheckResult(self.name, status, detail)


class _RepositoryCheck(BaseCheck):
    """Base for checks that need the memoised repository snapshot."""

    __slots__ = ("_context",)

    def __init__(self, name: str, context: DiagnosticContext) -> None:
        super().__init__(name)
        self._context = context


class GitRepositoryCheck(_RepositoryCheck):
    """Whether the working directory belongs to a Git repository."""

    __slots__ = ()

    def __init__(self, context: DiagnosticContext) -> None:
        super().__init__("Repository", context)

    async def run(self) -> CheckResult:
        info = await self._context.repository()
        if info is None:
            return CheckResult(
                self.name,
                CheckStatus.INFO,
                "Not inside a Git repository. FlowMarshal needs one from phase 3 onwards.",
            )
        return CheckResult(self.name, CheckStatus.OK, f"{info.name} ({info.root})")


class GitBranchCheck(_RepositoryCheck):
    """Current branch, or an explicit warning for a detached/unborn HEAD."""

    __slots__ = ()

    def __init__(self, context: DiagnosticContext) -> None:
        super().__init__("Git Branch", context)

    async def run(self) -> CheckResult:
        info = await self._context.repository()
        if info is None:
            return CheckResult(self.name, CheckStatus.INFO, "n/a - no repository")
        if info.branch is None:
            return CheckResult(
                self.name,
                CheckStatus.WARNING,
                "Detached HEAD or no commits yet.",
            )
        head = f" @ {info.head}" if info.head else ""
        return CheckResult(self.name, CheckStatus.OK, f"{info.branch}{head}")


class GitRemoteCheck(_RepositoryCheck):
    """URL of the ``origin`` remote, when configured."""

    __slots__ = ()

    def __init__(self, context: DiagnosticContext) -> None:
        super().__init__("Remote origin", context)

    async def run(self) -> CheckResult:
        info = await self._context.repository()
        if info is None:
            return CheckResult(self.name, CheckStatus.INFO, "n/a - no repository")
        if info.origin_url is None:
            return CheckResult(
                self.name,
                CheckStatus.INFO,
                "No 'origin' remote configured. Local-only work is supported.",
            )
        return CheckResult(self.name, CheckStatus.OK, info.origin_url)


class GitPendingChangesCheck(_RepositoryCheck):
    """Whether the working tree is clean."""

    __slots__ = ()

    def __init__(self, context: DiagnosticContext) -> None:
        super().__init__("Pending changes", context)

    async def run(self) -> CheckResult:
        info = await self._context.repository()
        if info is None:
            return CheckResult(self.name, CheckStatus.INFO, "n/a - no repository")
        if not info.is_dirty:
            return CheckResult(self.name, CheckStatus.OK, "Working tree clean")
        return CheckResult(
            self.name,
            CheckStatus.WARNING,
            f"{info.pending_changes} uncommitted entr{'y' if info.pending_changes == 1 else 'ies'}",
        )


class PtyHostCheck(BaseCheck):
    """Reports the .NET ConPTY host without requiring it to exist yet."""

    __slots__ = ("_context",)

    def __init__(self, context: DiagnosticContext) -> None:
        super().__init__("PTY Host")
        self._context = context

    async def run(self) -> CheckResult:
        pty = self._context.config.pty
        if not pty.enabled:
            return CheckResult(self.name, CheckStatus.INFO, "Disabled in configuration.")
        if pty.host_path is None:
            return CheckResult(
                self.name,
                CheckStatus.NOT_INSTALLED,
                "Not configured. Interactive sessions arrive in phase 6 (docs/pty-host.md).",
            )
        if pty.host_path.is_file():
            return CheckResult(self.name, CheckStatus.OK, str(pty.host_path))
        return CheckResult(
            self.name,
            CheckStatus.NOT_FOUND,
            f"pty.host_path points at {pty.host_path}, which does not exist.",
        )
