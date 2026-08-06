"""Deterministic in-process agent.

``fake`` exists so the orchestration pipeline can be exercised end to end
without launching a real CLI, consuming quota, or requiring authentication. It
touches neither PATH nor the filesystem, which keeps the test suite hermetic.

It is the only adapter that implements
:class:`~flowmarshal.domain.execution.ExecutableAgentAdapter` in phase 2
(ADR-0007). It stays a *test double for orchestration*, not a second workflow
engine: it records what it was asked to do and reports it back, and that is all.
"""

from __future__ import annotations

import asyncio

from flowmarshal.config.models import AgentSettings
from flowmarshal.domain.agents import (
    AgentCapabilities,
    AgentDescriptor,
    AgentId,
    AgentProbeResult,
    AgentProbeStatus,
)
from flowmarshal.domain.checkpoints import AgentCheckpointContribution
from flowmarshal.domain.clock import Clock, SystemClock
from flowmarshal.domain.execution import (
    AgentExecution,
    AgentExecutionRequest,
    AgentExecutionStatus,
    ExecutableAgentAdapter,
)
from flowmarshal.errors import AgentExecutionError, CheckpointError

__all__ = ["FAKE_AGENT_VERSION", "FAKE_CAPABILITIES", "FakeAgentAdapter"]

FAKE_AGENT_VERSION = "fake-agent 1.0"

#: The fake agent runs in-process, so it never needs a pseudo-console.
FAKE_CAPABILITIES = AgentCapabilities(
    interactive=False,
    managed_execution=True,
    structured_output=True,
    model_selection=False,
    session_resume=False,
    pty_required=False,
)


class FakeAgentAdapter(ExecutableAgentAdapter):
    """An always-answering agent whose behaviour is fully specified at construction."""

    __slots__ = (
        "_agent_id",
        "_briefings",
        "_cancelled",
        "_checkpoint_failure",
        "_clock",
        "_contribution",
        "_delay_seconds",
        "_detail",
        "_display_name",
        "_executions",
        "_settings",
        "_start_failure",
        "_status",
        "_version",
    )

    def __init__(
        self,
        settings: AgentSettings | None = None,
        *,
        agent_id: str = AgentId.FAKE.value,
        display_name: str | None = None,
        status: AgentProbeStatus = AgentProbeStatus.AVAILABLE,
        version: str | None = FAKE_AGENT_VERSION,
        detail: str = "Built-in agent; runs in-process and consumes no quota.",
        clock: Clock | None = None,
        delay_seconds: float = 0.0,
        start_failure: str | None = None,
        checkpoint_failure: str | None = None,
        contribution: AgentCheckpointContribution | None = None,
    ) -> None:
        """
        Args:
            settings: Configuration, if any. Defaults to ``executable="internal"``.
            agent_id: Identity to report. Overriding it lets a test stand in for
                a second agent - a relay needs two - without launching a real CLI.
            display_name: Human-facing label. Derived from ``agent_id`` by default.
            status: Status to report from :meth:`probe`. Overriding it lets tests
                simulate an unavailable agent without any environment manipulation.
            version: Version string to report.
            detail: Explanatory text shown by ``agent probe``.
            clock: Source of execution timestamps.
            delay_seconds: Artificial latency for :meth:`start` and
                :meth:`create_checkpoint_contribution`. Zero by default so the
                suite stays fast; tests that care about ordering set it.
            start_failure: When set, :meth:`start` raises with this message.
            checkpoint_failure: When set,
                :meth:`create_checkpoint_contribution` raises with this message.
            contribution: Fixed contribution to report instead of the generated one.
        """
        self._settings = settings or AgentSettings(executable="internal", version_args=[])
        self._agent_id = agent_id
        self._display_name = display_name or agent_id.capitalize()
        self._status = status
        self._version = version
        self._detail = detail
        self._clock = clock or SystemClock()
        self._delay_seconds = delay_seconds
        self._start_failure = start_failure
        self._checkpoint_failure = checkpoint_failure
        self._contribution = contribution
        self._executions: dict[str, AgentExecution] = {}
        self._briefings: dict[str, str] = {}
        self._cancelled: list[str] = []

    # -- metadata and diagnostics (phase 1 surface) --------------------- #

    @property
    def descriptor(self) -> AgentDescriptor:
        return AgentDescriptor(
            agent_id=self._agent_id,
            display_name=self._display_name,
            executable=self._settings.executable,
            enabled=self._settings.enabled,
            model=self._settings.model,
            capabilities=self._settings.capabilities or FAKE_CAPABILITIES,
        )

    async def probe(self) -> AgentProbeResult:
        available = self._status is AgentProbeStatus.AVAILABLE
        return AgentProbeResult(
            agent_id=self._agent_id,
            display_name=self._display_name,
            executable=self._settings.executable,
            status=self._status,
            resolved_path=None,
            version=self._version if available else None,
            exit_code=0 if available else None,
            detail=self._detail,
        )

    # -- execution (phase 2 surface) ------------------------------------ #

    async def start(self, request: AgentExecutionRequest) -> AgentExecution:
        """Record an execution and return it. No process is ever launched."""
        if self._start_failure is not None:
            raise AgentExecutionError(self._agent_id, self._start_failure)

        await self._pause()

        execution = AgentExecution(
            execution_id=request.execution_id,
            agent_id=self._agent_id,
            assignment_id=request.assignment_id,
            task_id=request.task_id,
            status=AgentExecutionStatus.RUNNING,
            started_at=self._clock.now(),
            workspace=request.workspace,
        )
        self._executions[execution.execution_id] = execution
        self._briefings[execution.execution_id] = request.briefing
        return execution

    async def create_checkpoint_contribution(
        self, execution: AgentExecution
    ) -> AgentCheckpointContribution:
        """Report what this execution claims to have done.

        Works for executions this instance never started. Each FlowMarshal
        command is a separate process, so by the time ``checkpoint create``
        runs, the execution exists only as persisted assignment state and is
        reconstructed from it.
        """
        if self._checkpoint_failure is not None:
            raise CheckpointError(
                f"Agent {self._agent_id!r} could not produce a checkpoint "
                f"contribution: {self._checkpoint_failure}. No event was recorded."
            )

        await self._pause()

        if self._contribution is not None:
            return self._contribution.model_copy(
                update={
                    "agent_id": self._agent_id,
                    "execution_id": execution.execution_id,
                }
            )

        known = execution.execution_id in self._executions
        return AgentCheckpointContribution(
            agent_id=self._agent_id,
            execution_id=execution.execution_id,
            summary=(
                f"Fake agent execution {execution.execution_id} on assignment "
                f"{execution.assignment_id}."
            ),
            completed=["Received the briefing", "Inspected the workspace"],
            pending=["Real work: the fake agent changes nothing on disk"],
            failed_attempts=[],
            notes=(
                "Generated by the built-in fake agent; no external CLI ran. "
                + (
                    "This execution was started by the current process."
                    if known
                    else "This execution was reconstructed from persisted state."
                )
            ),
        )

    async def cancel(self, execution: AgentExecution) -> None:
        """Mark the execution cancelled. There is no process to kill."""
        await self._pause()
        self._cancelled.append(execution.execution_id)
        self._executions.pop(execution.execution_id, None)

    async def _pause(self) -> None:
        if self._delay_seconds > 0:
            await asyncio.sleep(self._delay_seconds)

    # -- test introspection --------------------------------------------- #

    @property
    def started_executions(self) -> tuple[AgentExecution, ...]:
        """Executions this instance started, in insertion order."""
        return tuple(self._executions.values())

    @property
    def cancelled_execution_ids(self) -> tuple[str, ...]:
        """Executions that were cancelled through this instance."""
        return tuple(self._cancelled)

    def briefing_for(self, execution_id: str) -> str | None:
        """Prompt handed to an execution this instance started."""
        return self._briefings.get(execution_id)
