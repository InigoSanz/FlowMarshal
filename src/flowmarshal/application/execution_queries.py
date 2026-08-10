"""Read-only views over executions, and recovery from the ones that vanished.

Two jobs that share the same awkward fact: the projection says an execution is
RUNNING because that is the last thing the log recorded, and the process behind
it may have died with the machine. The log is not wrong - it is a record of what
was intended - but it needs reconciling with the operating system.

The rules for reconciliation are deliberately timid:

* a process id is checked for *existence*, and never killed;
* a process that still exists is left completely alone, because it might be a
  perfectly healthy agent, or it might be an unrelated program that inherited
  the id after a reboot;
* only an execution whose process is gone is closed, and only as
  ``INTERRUPTED`` - never as failed, and never as successful.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum

import psutil

from flowmarshal.application.dependencies import TaskServices
from flowmarshal.domain.events import AgentExecutionFinishedPayload
from flowmarshal.domain.runs import (
    ExecutionOutcome,
    ExecutionRecord,
    ExecutionStatus,
    ExecutionSummary,
)
from flowmarshal.domain.tasks import TaskState
from flowmarshal.errors import ExecutionNotFoundError, FlowMarshalError
from flowmarshal.storage.execution_repository import ExecutionRepository

__all__ = [
    "ExecutionDetail",
    "ExecutionReconciler",
    "ExecutionView",
    "ListExecutionsService",
    "ReconcileExecutionsReport",
    "ShowExecutionService",
    "StaleExecution",
    "StaleReason",
]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ExecutionView:
    """One row of ``flowmarshal execution list``."""

    summary: ExecutionSummary
    record: ExecutionRecord | None
    alive: bool | None = None
    """Whether the process still exists. ``None`` when it was not checked."""


@dataclass(frozen=True, slots=True)
class ExecutionDetail:
    """Everything ``flowmarshal execution show`` renders."""

    summary: ExecutionSummary | None
    record: ExecutionRecord
    alive: bool | None
    stdout_tail: tuple[str, ...] = ()
    stderr_tail: tuple[str, ...] = ()
    event_tail: tuple[str, ...] = ()


class ListExecutionsService:
    """Lists a task's executions, projection first, disk second."""

    __slots__ = ("_executions", "_services")

    def __init__(self, services: TaskServices, executions: ExecutionRepository) -> None:
        self._services = services
        self._executions = executions

    async def execute(
        self, task_id: str, *, assignment_id: str | None = None, check_processes: bool = True
    ) -> tuple[ExecutionView, ...]:
        """Return one view per execution, oldest first.

        Raises:
            TaskNotFoundError: The task does not exist.
        """
        await self._services.repository.load_spec(task_id)
        state = await self._services.project(task_id)
        records = {item.execution_id: item for item in await self._executions.list_records(task_id)}

        views: list[ExecutionView] = []
        for summary in state.executions:
            if assignment_id and summary.assignment_id != assignment_id:
                continue
            alive: bool | None = None
            if check_processes and summary.is_running:
                alive = _process_exists(summary.process_id)
            views.append(
                ExecutionView(
                    summary=summary,
                    record=records.get(summary.execution_id),
                    alive=alive,
                )
            )
        return tuple(views)


class ShowExecutionService:
    """Loads one execution with the tail of its logs."""

    __slots__ = ("_executions", "_services")

    def __init__(self, services: TaskServices, executions: ExecutionRepository) -> None:
        self._services = services
        self._executions = executions

    async def execute(self, task_id: str, execution_id: str, *, tail: int = 20) -> ExecutionDetail:
        """Show one execution.

        Raises:
            ExecutionNotFoundError: No such execution in this task.
        """
        await self._services.repository.load_spec(task_id)
        state = await self._services.project(task_id)

        try:
            record = await self._executions.load(task_id, execution_id)
        except FlowMarshalError as exc:
            raise ExecutionNotFoundError(
                execution_id, task_id, tuple(item.execution_id for item in state.executions)
            ) from exc

        summary = state.execution(execution_id)
        alive = _process_exists(record.process_id) if not record.is_finished else None

        return ExecutionDetail(
            summary=summary,
            record=record,
            alive=alive,
            stdout_tail=await self._executions.read_stream(
                task_id, execution_id, "stdout", limit=tail
            ),
            stderr_tail=await self._executions.read_stream(
                task_id, execution_id, "stderr", limit=tail
            ),
            event_tail=await self._executions.read_stream(
                task_id, execution_id, "events", limit=tail
            ),
        )


class StaleReason(StrEnum):
    """Why an execution needs reconciling."""

    PROCESS_GONE = "PROCESS_GONE"
    """The log says running; the operating system disagrees."""

    NO_PROCESS_ID = "NO_PROCESS_ID"
    """Recorded as running without ever reporting a process id."""

    STILL_RUNNING = "STILL_RUNNING"
    """The process is alive. Reported, never touched."""


@dataclass(frozen=True, slots=True)
class StaleExecution:
    """One execution whose record and reality disagree."""

    summary: ExecutionSummary
    reason: StaleReason
    detail: str

    @property
    def repairable(self) -> bool:
        """True when ``--repair`` may close this one."""
        return self.reason is not StaleReason.STILL_RUNNING


@dataclass(frozen=True, slots=True)
class ReconcileExecutionsReport:
    """What reconciliation found, and what it changed."""

    task_id: str
    stale: tuple[StaleExecution, ...] = ()
    repaired: tuple[str, ...] = ()
    state: TaskState | None = None

    @property
    def is_consistent(self) -> bool:
        """True when nothing needs repairing.

        A live process is reported but does not make a task inconsistent: it is
        the expected state while another terminal is running one.
        """
        return not self.repairable

    @property
    def repairable(self) -> tuple[StaleExecution, ...]:
        """The subset ``--repair`` would close."""
        return tuple(item for item in self.stale if item.repairable)


class ExecutionReconciler:
    """Compares executions the log calls running against the operating system."""

    __slots__ = ("_services",)

    def __init__(self, services: TaskServices) -> None:
        self._services = services

    async def execute(self, task_id: str, *, repair: bool = False) -> ReconcileExecutionsReport:
        """Find stale executions, and optionally close them.

        ``--repair`` only ever records an execution that is provably gone as
        interrupted. It never kills a process, never deletes a file and never
        decides that abandoned work succeeded.
        """
        services = self._services
        await services.repository.load_spec(task_id)
        state = await services.project(task_id)

        stale = tuple(self._inspect(item) for item in state.running_executions)

        if not repair:
            return ReconcileExecutionsReport(task_id=task_id, stale=stale, state=state)

        repaired: list[str] = []
        for item in stale:
            if not item.repairable:
                continue
            await self._close(task_id, item)
            repaired.append(item.summary.execution_id)

        refreshed = await services.refresh_state(task_id)
        remaining = tuple(item for item in stale if not item.repairable)
        return ReconcileExecutionsReport(
            task_id=task_id,
            stale=remaining,
            repaired=tuple(repaired),
            state=refreshed,
        )

    def _inspect(self, summary: ExecutionSummary) -> StaleExecution:
        if summary.process_id is None:
            return StaleExecution(
                summary=summary,
                reason=StaleReason.NO_PROCESS_ID,
                detail=(
                    "recorded as running but no process id was captured, so FlowMarshal "
                    "cannot tell whether it is alive"
                ),
            )

        if _process_exists(summary.process_id):
            return StaleExecution(
                summary=summary,
                reason=StaleReason.STILL_RUNNING,
                detail=(
                    f"process {summary.process_id} still exists. FlowMarshal will not adopt "
                    f"or kill a process it did not start in this run"
                ),
            )

        return StaleExecution(
            summary=summary,
            reason=StaleReason.PROCESS_GONE,
            detail=f"process {summary.process_id} no longer exists",
        )

    async def _close(self, task_id: str, stale: StaleExecution) -> None:
        """Record an abandoned execution as interrupted."""
        services = self._services
        summary = stale.summary
        await services.events.append(
            task_id,
            services.event_factory.agent_execution_finished(
                task_id,
                AgentExecutionFinishedPayload(
                    execution_id=summary.execution_id,
                    assignment_id=summary.assignment_id,
                    agent_id=summary.agent_id,
                    status=ExecutionStatus.INTERRUPTED.value,
                    outcome=ExecutionOutcome.INTERRUPTED.value,
                    exit_code=None,
                    duration_seconds=0.0,
                    summary=f"Reconciled: {stale.detail}. The workspace was left untouched.",
                ),
            ),
        )


def _process_exists(process_id: int | None) -> bool:
    """Whether a process with that id exists right now.

    Existence only. FlowMarshal never signals a process it finds this way: an id
    is reused by the operating system, and the thing answering to it after a
    reboot is somebody else's program.
    """
    if not process_id or process_id <= 0:
        return False
    return bool(psutil.pid_exists(process_id))
