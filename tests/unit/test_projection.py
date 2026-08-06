"""The projector: pure, deterministic, and strict about impossible histories."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from flowmarshal.domain.assignments import AssignmentStatus
from flowmarshal.domain.events import (
    ActorType,
    AssignmentStartedEvent,
    AssignmentStartedPayload,
    CheckpointCreatedEvent,
    CheckpointCreatedPayload,
    EventActor,
    HandoffCompletedEvent,
    HandoffCompletedPayload,
    TaskCreatedEvent,
    TaskCreatedPayload,
    TaskEvent,
    TaskStatusChangedEvent,
    TaskStatusChangedPayload,
)
from flowmarshal.domain.tasks import TaskStatus
from flowmarshal.errors import InvalidTransitionError, ProjectionError
from flowmarshal.projection.task_projector import TaskProjector, project_task

TASK = "FM-20260806-00000001"
START = datetime(2026, 8, 6, 11, 0, 0, tzinfo=UTC)
ACTOR = EventActor(type=ActorType.USER, id="local-user")


def _moment(sequence: int) -> datetime:
    return START + timedelta(seconds=sequence)


def _base(sequence: int) -> dict[str, object]:
    return {
        "sequence": sequence,
        "event_id": f"event-{sequence}",
        "task_id": TASK,
        "occurred_at": _moment(sequence),
        "actor": ACTOR,
    }


def created(sequence: int = 1, *, title: str = "Gestion de devoluciones") -> TaskCreatedEvent:
    return TaskCreatedEvent(
        **_base(sequence),
        payload=TaskCreatedPayload(title=title, repository_root=Path("C:\\Proyectos\\pedidos")),
    )


def activated(sequence: int) -> TaskStatusChangedEvent:
    return TaskStatusChangedEvent(
        **_base(sequence),
        payload=TaskStatusChangedPayload(
            previous=TaskStatus.CREATED,
            current=TaskStatus.ACTIVE,
            reason="First assignment started",
        ),
    )


def started(sequence: int, assignment: str, agent: str = "fake") -> AssignmentStartedEvent:
    return AssignmentStartedEvent(
        **_base(sequence),
        payload=AssignmentStartedPayload(
            assignment_id=assignment,
            agent_id=agent,
            execution_id=f"EXE-{assignment}",
        ),
    )


def checkpointed(
    sequence: int, checkpoint: str, assignment: str, agent: str = "fake"
) -> CheckpointCreatedEvent:
    return CheckpointCreatedEvent(
        **_base(sequence),
        payload=CheckpointCreatedPayload(
            checkpoint_id=checkpoint,
            assignment_id=assignment,
            agent_id=agent,
            branch="develop",
            head_commit="716e9d2",
            is_dirty=True,
            changed_files=3,
        ),
    )


def handed_off(
    sequence: int,
    *,
    source: str,
    target: str,
    checkpoint: str,
    source_agent: str = "fake",
    target_agent: str = "codex",
    reason: str | None = "Manual transfer",
    final: AssignmentStatus = AssignmentStatus.HANDED_OFF,
) -> HandoffCompletedEvent:
    return HandoffCompletedEvent(
        **_base(sequence),
        payload=HandoffCompletedPayload(
            source_assignment_id=source,
            source_agent_id=source_agent,
            source_final_status=final,
            target_assignment_id=target,
            target_agent_id=target_agent,
            checkpoint_id=checkpoint,
            reason=reason,
        ),
    )


def full_history() -> list[TaskEvent]:
    return [
        created(1),
        activated(2),
        started(3, "ASG-0001"),
        checkpointed(4, "CP-0001", "ASG-0001"),
        handed_off(5, source="ASG-0001", target="ASG-0002", checkpoint="CP-0001"),
    ]


# --------------------------------------------------------------------------- #
# Happy paths
# --------------------------------------------------------------------------- #


def test_task_created_alone() -> None:
    state = project_task([created()])

    assert state.task_id == TASK
    assert state.title == "Gestion de devoluciones"
    assert state.status is TaskStatus.CREATED
    assert state.last_sequence == 1
    assert state.created_at == _moment(1)
    assert state.assignments == []
    assert state.checkpoints == []


def test_assignment_started_makes_the_task_active() -> None:
    state = project_task([created(1), activated(2), started(3, "ASG-0001")])

    assert state.status is TaskStatus.ACTIVE
    assert len(state.assignments) == 1
    assignment = state.assignments[0]
    assert assignment.assignment_id == "ASG-0001"
    assert assignment.status is AssignmentStatus.RUNNING
    assert assignment.execution_id == "EXE-ASG-0001"
    assert assignment.agent_id == "fake"


def test_checkpoint_created_is_recorded() -> None:
    state = project_task(
        [created(1), activated(2), started(3, "ASG-0001"), checkpointed(4, "CP-0001", "ASG-0001")]
    )

    assert len(state.checkpoints) == 1
    reference = state.checkpoints[0]
    assert reference.checkpoint_id == "CP-0001"
    assert reference.assignment_id == "ASG-0001"
    assert reference.branch == "develop"
    assert reference.is_dirty
    assert state.latest_checkpoint is reference
    # A checkpoint does not change the assignment's status.
    assert state.assignments[0].status is AssignmentStatus.RUNNING


def test_handoff_moves_both_sides_at_once() -> None:
    state = project_task(full_history())

    source = state.assignment("ASG-0001")
    target = state.assignment("ASG-0002")

    assert source is not None
    assert target is not None
    assert source.status is AssignmentStatus.HANDED_OFF
    assert source.status is not AssignmentStatus.COMPLETED
    assert target.status is AssignmentStatus.READY
    assert target.agent_id == "codex"
    assert target.predecessor_assignment_id == "ASG-0001"
    assert target.predecessor_agent_id == "fake"
    assert target.source_checkpoint_id == "CP-0001"
    assert target.handoff_reason == "Manual transfer"
    assert state.active_assignments == (target,)


def test_the_same_events_always_produce_the_same_state() -> None:
    first = project_task(full_history())
    second = project_task(full_history())

    assert first == second
    assert first.model_dump(mode="json") == second.model_dump(mode="json")


def test_updated_at_tracks_the_last_event() -> None:
    state = project_task(full_history())

    assert state.created_at == _moment(1)
    assert state.updated_at == _moment(5)
    assert state.last_sequence == 5


def test_the_class_and_the_function_agree() -> None:
    assert TaskProjector().project(full_history()) == project_task(full_history())


# --------------------------------------------------------------------------- #
# Rejected histories
# --------------------------------------------------------------------------- #


def test_an_empty_log_cannot_be_projected() -> None:
    with pytest.raises(ProjectionError, match="empty event log"):
        project_task([])


def test_the_first_event_must_be_task_created() -> None:
    with pytest.raises(InvalidTransitionError) as excinfo:
        project_task([started(1, "ASG-0001")])

    assert "first event of a task must be TASK_CREATED" in str(excinfo.value)


def test_a_second_task_created_is_rejected() -> None:
    with pytest.raises(InvalidTransitionError, match="already created"):
        project_task([created(1), created(2)])


def test_a_sequence_gap_is_rejected() -> None:
    with pytest.raises(ProjectionError, match="not contiguous"):
        project_task([created(1), activated(3)])


def test_events_out_of_order_are_rejected() -> None:
    with pytest.raises(ProjectionError, match="not contiguous"):
        project_task([created(1), started(3, "ASG-0001"), activated(2)])


def test_an_assignment_cannot_start_on_a_created_task() -> None:
    """The status change is load-bearing, not decorative."""
    with pytest.raises(InvalidTransitionError) as excinfo:
        project_task([created(1), started(2, "ASG-0001")])

    assert "an assignment can only start on an ACTIVE task" in str(excinfo.value)


def test_an_assignment_cannot_start_twice() -> None:
    with pytest.raises(InvalidTransitionError) as excinfo:
        project_task([created(1), activated(2), started(3, "ASG-1"), started(4, "ASG-1")])

    assert "ASG-1 is RUNNING" in str(excinfo.value)
    assert "only a PENDING or READY assignment can start" in str(excinfo.value)


def test_a_status_change_from_the_wrong_state_is_rejected() -> None:
    with pytest.raises(InvalidTransitionError) as excinfo:
        project_task([created(1), activated(2), activated(3)])

    assert "records a transition from CREATED but the task is ACTIVE" in str(excinfo.value)


def test_a_status_change_that_changes_nothing_is_rejected() -> None:
    noop = TaskStatusChangedEvent(
        **_base(2),
        payload=TaskStatusChangedPayload(previous=TaskStatus.CREATED, current=TaskStatus.CREATED),
    )

    with pytest.raises(InvalidTransitionError, match="does not change anything"):
        project_task([created(1), noop])


def test_a_checkpoint_for_an_unknown_assignment_is_rejected() -> None:
    with pytest.raises(InvalidTransitionError, match="does not exist"):
        project_task(
            [created(1), activated(2), started(3, "ASG-1"), checkpointed(4, "CP-1", "ASG-9")]
        )


def test_a_duplicated_checkpoint_is_rejected() -> None:
    with pytest.raises(InvalidTransitionError, match="checkpoint CP-1 already exists"):
        project_task(
            [
                created(1),
                activated(2),
                started(3, "ASG-1"),
                checkpointed(4, "CP-1", "ASG-1"),
                checkpointed(5, "CP-1", "ASG-1"),
            ]
        )


def test_a_handoff_from_an_unknown_assignment_is_rejected() -> None:
    with pytest.raises(InvalidTransitionError, match="does not exist"):
        project_task(
            [
                created(1),
                activated(2),
                started(3, "ASG-1"),
                checkpointed(4, "CP-1", "ASG-1"),
                handed_off(5, source="ASG-9", target="ASG-2", checkpoint="CP-1"),
            ]
        )


def test_a_handoff_from_an_already_handed_off_assignment_is_rejected() -> None:
    history = [
        *full_history(),
        checkpointed(6, "CP-0002", "ASG-0002"),
        handed_off(7, source="ASG-0001", target="ASG-0003", checkpoint="CP-0002"),
    ]

    with pytest.raises(InvalidTransitionError, match="cannot be handed off"):
        project_task(history)


def test_a_handoff_must_leave_the_source_handed_off() -> None:
    history = [
        created(1),
        activated(2),
        started(3, "ASG-1"),
        checkpointed(4, "CP-1", "ASG-1"),
        handed_off(
            5,
            source="ASG-1",
            target="ASG-2",
            checkpoint="CP-1",
            final=AssignmentStatus.COMPLETED,
        ),
    ]

    with pytest.raises(InvalidTransitionError) as excinfo:
        project_task(history)

    assert "must end as HANDED_OFF, not COMPLETED" in str(excinfo.value)


def test_a_handoff_referencing_an_unknown_checkpoint_is_rejected() -> None:
    history = [
        created(1),
        activated(2),
        started(3, "ASG-1"),
        handed_off(4, source="ASG-1", target="ASG-2", checkpoint="CP-missing"),
    ]

    with pytest.raises(InvalidTransitionError, match="was never recorded"):
        project_task(history)


def test_a_handoff_onto_an_existing_assignment_is_rejected() -> None:
    history = [
        created(1),
        activated(2),
        started(3, "ASG-1"),
        started(4, "ASG-2"),
        checkpointed(5, "CP-1", "ASG-1"),
        handed_off(6, source="ASG-1", target="ASG-2", checkpoint="CP-1"),
    ]

    with pytest.raises(InvalidTransitionError, match="ASG-2 already exists"):
        project_task(history)
