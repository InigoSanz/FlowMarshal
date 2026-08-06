"""Use case: start an assignment under an agent."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from flowmarshal.application.briefing import build_briefing
from flowmarshal.application.dependencies import TaskServices
from flowmarshal.domain.assignments import Assignment
from flowmarshal.domain.events import AssignmentStartedPayload, TaskStatusChangedPayload
from flowmarshal.domain.execution import AgentExecution, AgentExecutionRequest
from flowmarshal.domain.tasks import TaskState, TaskStatus
from flowmarshal.errors import AssignmentNotFoundError

__all__ = ["StartAssignmentService", "StartedAssignment"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class StartedAssignment:
    """Result of starting an assignment."""

    assignment: Assignment
    execution: AgentExecution
    state: TaskState
    briefing_path: Path


class StartAssignmentService:
    """Starts an agent, then records that it started.

    Order matters: the agent is started first, so a failure to launch it leaves
    no ``ASSIGNMENT_STARTED`` behind claiming otherwise.
    """

    __slots__ = ("_services",)

    def __init__(self, services: TaskServices) -> None:
        self._services = services

    async def execute(self, task_id: str, agent_id: str) -> StartedAssignment:
        """Create an assignment and start it.

        Args:
            task_id: Task to work on.
            agent_id: Agent to run. Must implement the executable contract.

        Raises:
            TaskNotFoundError: The task does not exist.
            UnknownAgentError: The agent is not registered.
            AgentNotExecutableError: The agent cannot be run in this phase.
            AgentExecutionError: The agent refused to start.
        """
        services = self._services
        spec = await services.repository.load_spec(task_id)
        state = await services.project(task_id)
        adapter = services.executable_agent(agent_id)

        assignment_id = services.ids.new_assignment_id()
        execution_id = services.ids.new_execution_id()

        briefing = build_briefing(spec, assignment_id=assignment_id, agent_id=agent_id)
        briefing_path = await services.repository.save_briefing(task_id, execution_id, briefing)

        execution = await adapter.start(
            AgentExecutionRequest(
                task_id=task_id,
                assignment_id=assignment_id,
                execution_id=execution_id,
                agent_id=agent_id,
                workspace=spec.repository.root,
                briefing=briefing,
            )
        )

        await self._ensure_task_active(state)
        await services.events.append(
            task_id,
            services.event_factory.assignment_started(
                task_id,
                AssignmentStartedPayload(
                    assignment_id=assignment_id,
                    agent_id=agent_id,
                    execution_id=execution_id,
                ),
            ),
        )

        refreshed = await services.refresh_state(task_id)
        assignment = refreshed.assignment(assignment_id)
        if assignment is None:  # pragma: no cover - the projector just created it
            raise AssignmentNotFoundError(assignment_id, task_id, refreshed_ids(refreshed))

        logger.debug("Started assignment %s on task %s", assignment_id, task_id)
        return StartedAssignment(
            assignment=assignment,
            execution=execution,
            state=refreshed,
            briefing_path=briefing_path,
        )

    async def _ensure_task_active(self, state: TaskState) -> None:
        """Record the CREATED -> ACTIVE transition, once per task.

        The projector refuses ``ASSIGNMENT_STARTED`` on a task that is not
        ACTIVE, so this event is load-bearing rather than decorative, and it is
        appended first for exactly that reason.
        """
        if state.status is not TaskStatus.CREATED:
            return

        services = self._services
        await services.events.append(
            state.task_id,
            services.event_factory.task_status_changed(
                state.task_id,
                TaskStatusChangedPayload(
                    previous=TaskStatus.CREATED,
                    current=TaskStatus.ACTIVE,
                    reason="First assignment started",
                ),
            ),
        )


def refreshed_ids(state: TaskState) -> tuple[str, ...]:
    """Assignment ids present in a state, for error messages."""
    return tuple(item.assignment_id for item in state.assignments)
