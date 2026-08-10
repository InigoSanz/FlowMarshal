"""Shared implementation for adapters that wrap an external CLI.

Phase 1 scope: metadata and diagnostics only. Starting sessions, checkpoints
and cancellation belong to phases 2 and 5 and are deliberately absent, so
nothing here is a stub that "compiles but does nothing".
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import ClassVar

from flowmarshal.config.models import AgentSettings
from flowmarshal.domain.agents import (
    AgentAdapter,
    AgentCapabilities,
    AgentDescriptor,
    AgentId,
    AgentProbeResult,
    AgentProbeStatus,
)
from flowmarshal.domain.clock import Clock, SystemClock
from flowmarshal.domain.process import ProcessOutcome, ProcessRequest, ProcessRunner
from flowmarshal.processes.executables import ResolvedExecutable, resolve_executable

__all__ = ["ExecutableResolver", "ExternalCliAgentAdapter"]

logger = logging.getLogger(__name__)

#: Injected so tests can describe PATH instead of depending on the real machine.
ExecutableResolver = Callable[[str], ResolvedExecutable | None]


class ExternalCliAgentAdapter(AgentAdapter):
    """Base for ``claude``, ``codex``, ``agent`` and ``agy``.

    Subclasses declare identity and capabilities; everything behavioural lives
    here so probing works identically for all of them.
    """

    AGENT_ID: ClassVar[AgentId]
    DISPLAY_NAME: ClassVar[str]
    DEFAULT_CAPABILITIES: ClassVar[AgentCapabilities]

    __slots__ = ("_clock", "_resolver", "_runner", "_settings")

    def __init__(
        self,
        settings: AgentSettings,
        runner: ProcessRunner,
        *,
        resolver: ExecutableResolver = resolve_executable,
        clock: Clock | None = None,
    ) -> None:
        """
        Args:
            settings: Configured executable, model, probe arguments and timeout.
            runner: The only channel to the OS.
            resolver: PATH lookup, overridable in tests.
            clock: Time source for capability probes. Injected so a probed
                capability matrix is reproducible in tests.
        """
        self._settings = settings
        self._runner = runner
        self._resolver = resolver
        self._clock = clock or SystemClock()

    @property
    def descriptor(self) -> AgentDescriptor:
        return AgentDescriptor(
            agent_id=self.AGENT_ID.value,
            display_name=self.DISPLAY_NAME,
            executable=self._settings.executable,
            enabled=self._settings.enabled,
            model=self._settings.model,
            capabilities=self._settings.capabilities or self.DEFAULT_CAPABILITIES,
        )

    async def probe(self) -> AgentProbeResult:
        executable = self._settings.executable

        if not self._settings.enabled:
            return self._result(
                AgentProbeStatus.DISABLED,
                detail=(
                    f"Disabled in configuration. Set agents.{self.AGENT_ID.value}.enabled "
                    f"to true to use it."
                ),
            )

        resolved = self._resolver(executable)
        if resolved is None:
            return self._result(
                AgentProbeStatus.NOT_FOUND,
                detail=(
                    f"{executable!r} is not on PATH. Install the CLI, or set "
                    f"agents.{self.AGENT_ID.value}.executable to its full path."
                ),
            )

        if not self._settings.version_args:
            return self._result(
                AgentProbeStatus.AVAILABLE,
                resolved=resolved,
                detail="Executable resolved; no version query is configured.",
            )

        return await self._probe_version(resolved)

    async def _probe_version(self, resolved: ResolvedExecutable) -> AgentProbeResult:
        """Run the configured version query, tolerating every failure mode."""
        arguments = self._settings.version_args
        result = await self._runner.run(
            ProcessRequest(
                command=[self._settings.executable, *arguments],
                timeout_seconds=self._settings.probe_timeout_seconds,
            )
        )

        rendered = " ".join(arguments)

        if result.outcome is ProcessOutcome.NOT_FOUND:
            return self._result(
                AgentProbeStatus.NOT_FOUND,
                detail=result.detail or f"{self._settings.executable!r} disappeared from PATH.",
            )

        if result.outcome is ProcessOutcome.FAILED_TO_START:
            logger.warning("Could not start %s: %s", resolved.path, result.detail)
            return self._result(
                AgentProbeStatus.ERROR,
                resolved=resolved,
                detail=result.detail or f"{resolved.path} could not be started.",
            )

        if result.outcome is ProcessOutcome.TIMED_OUT:
            # The binary exists, so the agent is usable; only the probe failed.
            return self._result(
                AgentProbeStatus.AVAILABLE,
                resolved=resolved,
                detail=(
                    f"Executable resolved, but '{rendered}' did not answer within "
                    f"{self._settings.probe_timeout_seconds:g}s."
                ),
            )

        if result.exit_code != 0:
            # Not every CLI implements --version. Presence is what matters.
            return self._result(
                AgentProbeStatus.AVAILABLE,
                resolved=resolved,
                exit_code=result.exit_code,
                detail=(
                    f"Executable resolved, but '{rendered}' exited with "
                    f"{result.exit_code}: {result.first_stderr_line() or 'no output'}"
                ),
            )

        version = result.first_stdout_line() or result.first_stderr_line() or None
        return self._result(
            AgentProbeStatus.AVAILABLE,
            resolved=resolved,
            version=version,
            exit_code=result.exit_code,
        )

    def _result(
        self,
        status: AgentProbeStatus,
        *,
        resolved: ResolvedExecutable | None = None,
        version: str | None = None,
        exit_code: int | None = None,
        detail: str = "",
    ) -> AgentProbeResult:
        return AgentProbeResult(
            agent_id=self.AGENT_ID.value,
            display_name=self.DISPLAY_NAME,
            executable=self._settings.executable,
            status=status,
            resolved_path=resolved.path if resolved else None,
            version=version,
            exit_code=exit_code,
            detail=detail,
        )
