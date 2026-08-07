"""Use case: mark a fake assignment finished.

A development tool, not a feature. Phase 4 needs a way to satisfy a dependency
so the DAG can be exercised, and no agent can really finish anything yet.

It is therefore restricted to the built-in fake agent. Letting a user declare a
real agent's work complete without evidence would undermine the one rule the
product exists to enforce: **completion is proven, not asserted**. When real
agents arrive in phase 5, completion comes from verification, not from a flag.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from flowmarshal.application.create_checkpoint import CreateCheckpointService
from flowmarshal.application.dependencies import TaskServices
from flowmarshal.domain.agents import AgentId
from flowmarshal.domain.assignments import Assignment, AssignmentStatus
from flowmarshal.domain.checkpoints import Checkpoint
from flowmarshal.domain.events import AssignmentCompletedPayload
from flowmarshal.domain.readiness import AssignmentReadiness, evaluate_readiness
from flowmarshal.domain.tasks import TaskState
from flowmarshal.errors import AssignmentNotCompletableError, AssignmentNotFoundError

__all__ = ["CompleteAssignmentService", "CompletedAssignment"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CompletedAssignment:
    """The outcome of completing an assignment."""

    assignment: Assignment
    state: TaskState
    checkpoint: Checkpoint | None
    unblocked: tuple[str, ...]
    """Assignments whose last dependency this completion satisfied."""


class CompleteAssignmentService:
    """Marks a running fake assignment complete."""

    __slots__ = ("_services",)

    def __init__(self, services: TaskServices) -> None:
        self._services = services

    async def execute(
        self,
        task_id: str,
        assignment_id: str,
        *,
        summary: str,
        with_checkpoint: bool = False,
    ) -> CompletedAssignment:
        """Complete an assignment and report what it unblocked.

        Raises:
            TaskNotFoundError: The task does not exist.
            AssignmentNotFoundError: The assignment does not belong to the task.
            AssignmentNotCompletableError: It is not RUNNING, or its agent is
                not the built-in fake.
        """
        services = self._services
        # Loaded for its side effect: an unknown task must fail here, not later.
        await services.repository.load_spec(task_id)
        state = await services.project(task_id)

        assignment = state.assignment(assignment_id)
        if assignment is None:
            raise AssignmentNotFoundError(
                assignment_id, task_id, tuple(item.assignment_id for item in state.assignments)
            )

        if assignment.agent_id != AgentId.FAKE.value:
            raise AssignmentNotCompletableError(
                f"Assignment {assignment_id} is held by agent {assignment.agent_id!r}. "
                f"Completing work by hand is limited to the built-in 'fake' agent: "
                f"FlowMarshal decides a real agent is finished from verification, never from "
                f"an assertion. Real execution arrives in phase 5."
            )
        if assignment.status is not AssignmentStatus.RUNNING:
            raise AssignmentNotCompletableError(
                f"Assignment {assignment_id} is {assignment.status.value}; only a RUNNING "
                f"assignment can be completed."
            )

        checkpoint: Checkpoint | None = None
        if with_checkpoint:
            captured = await CreateCheckpointService(services).execute(task_id, assignment_id)
            checkpoint = captured.checkpoint

        await services.events.append(
            task_id,
            services.event_factory.assignment_completed(
                task_id,
                AssignmentCompletedPayload(
                    assignment_id=assignment_id,
                    agent_id=assignment.agent_id,
                    summary=summary,
                    checkpoint_id=checkpoint.checkpoint_id if checkpoint else None,
                ),
            ),
        )

        refreshed = await services.refresh_state(task_id)
        completed = refreshed.assignment(assignment_id)
        if completed is None:  # pragma: no cover - just projected
            raise AssignmentNotFoundError(assignment_id, task_id, ())

        logger.debug("Completed assignment %s of task %s", assignment_id, task_id)
        return CompletedAssignment(
            assignment=completed,
            state=refreshed,
            checkpoint=checkpoint,
            unblocked=_newly_unblocked(state, refreshed),
        )


def _newly_unblocked(before: TaskState, after: TaskState) -> tuple[str, ...]:
    """Assignments that were waiting on dependencies and no longer are.

    Compared rather than tracked, because readiness itself is derived (see
    :mod:`flowmarshal.domain.readiness`). The test is specifically about
    dependencies: an assignment that still lacks a workspace has been unblocked
    even though it cannot start yet.
    """
    previous = {item.assignment_id: item for item in before.assignments}
    current = {item.assignment_id: item for item in after.assignments}

    unblocked: list[str] = []
    for assignment_id, assignment in current.items():
        was = previous.get(assignment_id)
        if was is None:
            continue
        waiting = AssignmentReadiness.WAITING_FOR_DEPENDENCIES
        if (
            evaluate_readiness(was, previous).readiness is waiting
            and evaluate_readiness(assignment, current).readiness is not waiting
        ):
            unblocked.append(assignment_id)
    return tuple(unblocked)
