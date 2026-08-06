"""Turns an event log into a :class:`TaskState`.

Deliberately pure: no I/O, no Git, no Typer, no Rich, no clock. The same
sequence of events always produces the same state, which is what makes
``state.yaml`` disposable and ``flowmarshal task rebuild-state --check``
meaningful.

The projector is also the place where impossible histories are caught. It
refuses to invent a plausible state from an event that cannot follow the one
before it, because a projection that quietly disagrees with the log is worse
than an error.
"""

from __future__ import annotations

from collections.abc import Iterable

from flowmarshal.domain.assignments import Assignment, AssignmentStatus
from flowmarshal.domain.events import (
    AssignmentStartedEvent,
    CheckpointCreatedEvent,
    EventType,
    HandoffCompletedEvent,
    TaskCreatedEvent,
    TaskEvent,
    TaskStatusChangedEvent,
)
from flowmarshal.domain.tasks import CheckpointRef, TaskState, TaskStatus
from flowmarshal.errors import InvalidTransitionError, ProjectionError

__all__ = ["TaskProjector", "project_task"]


class TaskProjector:
    """Folds events into state."""

    __slots__ = ()

    def project(self, events: Iterable[TaskEvent]) -> TaskState:
        """Build the state described by ``events``.

        Args:
            events: The complete log, in order, starting at sequence 1.

        Returns:
            The state after the last event.

        Raises:
            ProjectionError: The log is empty, does not start with
                ``TASK_CREATED``, or its sequences are not contiguous.
            InvalidTransitionError: An event cannot follow the state before it.
        """
        return project_task(events)


def project_task(events: Iterable[TaskEvent]) -> TaskState:
    """Functional form of :meth:`TaskProjector.project`."""
    ordered = list(events)
    if not ordered:
        msg = "cannot project a task from an empty event log"
        raise ProjectionError(msg)

    _require_contiguous(ordered)

    first = ordered[0]
    if not isinstance(first, TaskCreatedEvent):
        raise InvalidTransitionError(
            first.sequence,
            str(first.event_type),
            f"the first event of a task must be {EventType.TASK_CREATED}",
        )

    builder = _StateBuilder(first)
    for event in ordered[1:]:
        builder.apply(event)
    return builder.build()


def _require_contiguous(events: list[TaskEvent]) -> None:
    for expected, event in enumerate(events, start=1):
        if event.sequence != expected:
            msg = (
                f"event log is not contiguous: expected sequence {expected}, "
                f"found {event.sequence} ({event.event_type})"
            )
            raise ProjectionError(msg)


class _StateBuilder:
    """Mutable accumulator, converted to a frozen :class:`TaskState` at the end."""

    __slots__ = (
        "_assignments",
        "_checkpoints",
        "_created_at",
        "_last_sequence",
        "_status",
        "_task_id",
        "_title",
        "_updated_at",
    )

    def __init__(self, created: TaskCreatedEvent) -> None:
        self._task_id = created.task_id
        self._title = created.payload.title
        self._status = TaskStatus.CREATED
        self._created_at = created.occurred_at
        self._updated_at = created.occurred_at
        self._last_sequence = created.sequence
        self._assignments: dict[str, Assignment] = {}
        self._checkpoints: list[CheckpointRef] = []

    def build(self) -> TaskState:
        return TaskState(
            task_id=self._task_id,
            title=self._title,
            status=self._status,
            created_at=self._created_at,
            updated_at=self._updated_at,
            last_sequence=self._last_sequence,
            assignments=list(self._assignments.values()),
            checkpoints=list(self._checkpoints),
        )

    def apply(self, event: TaskEvent) -> None:
        """Apply one event, rejecting it when the state does not allow it."""
        if isinstance(event, TaskCreatedEvent):
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"task {self._task_id} was already created at sequence 1",
            )
        if isinstance(event, TaskStatusChangedEvent):
            self._apply_status_changed(event)
        elif isinstance(event, AssignmentStartedEvent):
            self._apply_assignment_started(event)
        elif isinstance(event, CheckpointCreatedEvent):
            self._apply_checkpoint_created(event)
        elif isinstance(event, HandoffCompletedEvent):
            self._apply_handoff_completed(event)

        self._last_sequence = event.sequence
        self._updated_at = event.occurred_at

    # ------------------------------------------------------------------ #

    def _apply_status_changed(self, event: TaskStatusChangedEvent) -> None:
        payload = event.payload
        if payload.previous is not self._status:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"it records a transition from {payload.previous} but the task is {self._status}",
            )
        if payload.previous is payload.current:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"it does not change anything (both sides are {payload.current})",
            )
        self._status = payload.current

    def _apply_assignment_started(self, event: AssignmentStartedEvent) -> None:
        payload = event.payload
        if self._status is not TaskStatus.ACTIVE:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"the task is {self._status}; an assignment can only start on an "
                f"{TaskStatus.ACTIVE} task",
            )
        if payload.assignment_id in self._assignments:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"assignment {payload.assignment_id} already exists",
            )
        self._assignments[payload.assignment_id] = Assignment(
            assignment_id=payload.assignment_id,
            task_id=self._task_id,
            agent_id=payload.agent_id,
            status=AssignmentStatus.RUNNING,
            created_at=event.occurred_at,
            updated_at=event.occurred_at,
            execution_id=payload.execution_id,
        )

    def _apply_checkpoint_created(self, event: CheckpointCreatedEvent) -> None:
        payload = event.payload
        assignment = self._require_assignment(event, payload.assignment_id)
        if assignment.is_terminal:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"assignment {assignment.assignment_id} is {assignment.status}",
            )
        if any(item.checkpoint_id == payload.checkpoint_id for item in self._checkpoints):
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"checkpoint {payload.checkpoint_id} already exists",
            )
        self._checkpoints.append(
            CheckpointRef(
                checkpoint_id=payload.checkpoint_id,
                assignment_id=payload.assignment_id,
                agent_id=payload.agent_id,
                created_at=event.occurred_at,
                branch=payload.branch,
                head_commit=payload.head_commit,
                is_dirty=payload.is_dirty,
            )
        )

    def _apply_handoff_completed(self, event: HandoffCompletedEvent) -> None:
        payload = event.payload
        source = self._require_assignment(event, payload.source_assignment_id)

        if not source.is_transferable:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"assignment {source.assignment_id} is {source.status} and cannot be handed off",
            )
        if payload.source_final_status is not AssignmentStatus.HANDED_OFF:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"a handed-off assignment must end as {AssignmentStatus.HANDED_OFF}, "
                f"not {payload.source_final_status}",
            )
        if payload.target_assignment_id in self._assignments:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"assignment {payload.target_assignment_id} already exists",
            )
        if not any(item.checkpoint_id == payload.checkpoint_id for item in self._checkpoints):
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"checkpoint {payload.checkpoint_id} was never recorded, so there is nothing "
                f"to hand over",
            )

        # One event, both sides: the projection can never observe a source that
        # was handed off to an assignment that does not exist yet.
        self._assignments[source.assignment_id] = source.model_copy(
            update={
                "status": AssignmentStatus.HANDED_OFF,
                "updated_at": event.occurred_at,
            }
        )
        self._assignments[payload.target_assignment_id] = Assignment(
            assignment_id=payload.target_assignment_id,
            task_id=self._task_id,
            agent_id=payload.target_agent_id,
            status=AssignmentStatus.READY,
            created_at=event.occurred_at,
            updated_at=event.occurred_at,
            predecessor_assignment_id=source.assignment_id,
            predecessor_agent_id=source.agent_id,
            source_checkpoint_id=payload.checkpoint_id,
            handoff_reason=payload.reason,
        )

    def _require_assignment(self, event: TaskEvent, assignment_id: str) -> Assignment:
        assignment = self._assignments.get(assignment_id)
        if assignment is None:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"assignment {assignment_id} does not exist on task {self._task_id}",
            )
        return assignment
