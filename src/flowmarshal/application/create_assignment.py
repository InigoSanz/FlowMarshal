"""Use case: declare an assignment before anything runs."""

from __future__ import annotations

import logging

from flowmarshal.application.dependencies import TaskServices
from flowmarshal.domain.assignments import Assignment
from flowmarshal.domain.events import AssignmentCreatedPayload
from flowmarshal.errors import AssignmentNotFoundError

__all__ = ["CreateAssignmentService"]

logger = logging.getLogger(__name__)


class CreateAssignmentService:
    """Creates a ``PENDING`` assignment.

    Nothing is launched and no workspace exists yet. Separating this from
    starting is what lets a plan lay out several assignments, prepare their
    worktrees, and only then set agents going (ADR-0009).
    """

    __slots__ = ("_services",)

    def __init__(self, services: TaskServices) -> None:
        self._services = services

    async def execute(
        self,
        task_id: str,
        agent_id: str,
        *,
        predecessor_assignment_id: str | None = None,
        workspace_id: str | None = None,
    ) -> Assignment:
        """Declare an assignment for ``agent_id``.

        Raises:
            TaskNotFoundError: The task does not exist.
            UnknownAgentError: The agent is not registered.
            AgentNotExecutableError: The agent cannot be run in this phase.
        """
        services = self._services
        await services.repository.load_spec(task_id)

        # Validated now rather than at start: declaring an assignment for an
        # agent FlowMarshal cannot drive at all only postpones the same error.
        # Whether the installed CLI allows a headless write mode is checked when
        # the assignment starts, not here.
        services.assignable_agent(agent_id)

        assignment_id = services.ids.new_assignment_id()
        await services.events.append(
            task_id,
            services.event_factory.assignment_created(
                task_id,
                AssignmentCreatedPayload(
                    assignment_id=assignment_id,
                    agent_id=agent_id,
                    predecessor_assignment_id=predecessor_assignment_id,
                    workspace_id=workspace_id,
                ),
            ),
        )

        state = await services.refresh_state(task_id)
        assignment = state.assignment(assignment_id)
        if assignment is None:  # pragma: no cover - the projector just created it
            raise AssignmentNotFoundError(assignment_id, task_id, ())

        logger.debug("Created assignment %s on task %s", assignment_id, task_id)
        return assignment
