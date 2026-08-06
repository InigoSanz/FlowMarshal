"""Projection of the assignment and workspace lifecycle events."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from flowmarshal.domain.assignments import AssignmentStatus
from flowmarshal.domain.events import (
    ActorType,
    AssignmentCreatedEvent,
    AssignmentCreatedPayload,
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
    WorkspacePreparedEvent,
    WorkspacePreparedPayload,
    WorkspaceRemovedEvent,
    WorkspaceRemovedPayload,
)
from flowmarshal.domain.tasks import TaskStatus
from flowmarshal.domain.workspaces import WorkspaceKind, WorkspaceStatus
from flowmarshal.errors import InvalidTransitionError
from flowmarshal.projection.task_projector import project_task

TASK = "FM-20260806-00000001"
REPO = Path("C:\\Repositorio Personal\\pedidos api")
BASE = "716e9d2aaaabbbbccccddddeeeeffff000011112"
START = datetime(2026, 8, 6, 11, 0, 0, tzinfo=UTC)
ACTOR = EventActor(type=ActorType.USER, id="local-user")


def _base(sequence: int) -> dict[str, object]:
    return {
        "sequence": sequence,
        "event_id": f"event-{sequence}",
        "task_id": TASK,
        "occurred_at": START + timedelta(seconds=sequence),
        "actor": ACTOR,
    }


def created(sequence: int = 1) -> TaskCreatedEvent:
    return TaskCreatedEvent(
        **_base(sequence),
        payload=TaskCreatedPayload(title="Gestion de devoluciones", repository_root=REPO),
    )


def activated(sequence: int) -> TaskStatusChangedEvent:
    return TaskStatusChangedEvent(
        **_base(sequence),
        payload=TaskStatusChangedPayload(previous=TaskStatus.CREATED, current=TaskStatus.ACTIVE),
    )


def assigned(sequence: int, assignment: str, agent: str = "fake") -> AssignmentCreatedEvent:
    return AssignmentCreatedEvent(
        **_base(sequence),
        payload=AssignmentCreatedPayload(assignment_id=assignment, agent_id=agent),
    )


def prepared(
    sequence: int,
    workspace: str,
    *,
    assignment: str | None = None,
    branch: str | None = None,
    kind: WorkspaceKind = WorkspaceKind.ASSIGNMENT,
) -> WorkspacePreparedEvent:
    return WorkspacePreparedEvent(
        **_base(sequence),
        payload=WorkspacePreparedPayload(
            workspace_id=workspace,
            kind=kind,
            assignment_id=assignment,
            repository_root=REPO,
            worktree_path=Path(f"C:\\w\\abc\\task\\{workspace.lower()}"),
            branch_name=branch or f"flowmarshal/t/{workspace.lower()}",
            base_commit=BASE,
            head_commit=BASE,
            verified=True,
        ),
    )


def started(
    sequence: int, assignment: str, *, workspace: str | None = None, agent: str = "fake"
) -> AssignmentStartedEvent:
    return AssignmentStartedEvent(
        **_base(sequence),
        payload=AssignmentStartedPayload(
            assignment_id=assignment,
            agent_id=agent,
            execution_id=f"EXE-{assignment}",
            workspace_id=workspace,
        ),
    )


def checkpointed(sequence: int, checkpoint: str, assignment: str) -> CheckpointCreatedEvent:
    return CheckpointCreatedEvent(
        **_base(sequence),
        payload=CheckpointCreatedPayload(
            checkpoint_id=checkpoint, assignment_id=assignment, agent_id="fake"
        ),
    )


def handed_off(
    sequence: int, *, source: str, target: str, checkpoint: str, workspace: str | None
) -> HandoffCompletedEvent:
    return HandoffCompletedEvent(
        **_base(sequence),
        payload=HandoffCompletedPayload(
            source_assignment_id=source,
            source_agent_id="fake",
            source_final_status=AssignmentStatus.HANDED_OFF,
            target_assignment_id=target,
            target_agent_id="fake",
            checkpoint_id=checkpoint,
            workspace_id=workspace,
            reason="Limite de uso",
        ),
    )


def removed(
    sequence: int, workspace: str, *, branch_deleted: bool = False
) -> WorkspaceRemovedEvent:
    return WorkspaceRemovedEvent(
        **_base(sequence),
        payload=WorkspaceRemovedPayload(
            workspace_id=workspace,
            previous_path=Path(f"C:\\w\\abc\\task\\{workspace.lower()}"),
            branch_name=f"flowmarshal/t/{workspace.lower()}",
            branch_deleted=branch_deleted,
        ),
    )


def lifecycle() -> list[TaskEvent]:
    """assign -> prepare -> start, the explicit three-step flow."""
    return [
        created(1),
        assigned(2, "ASG-1"),
        prepared(3, "WS-1", assignment="ASG-1"),
        activated(4),
        started(5, "ASG-1", workspace="WS-1"),
    ]


# --------------------------------------------------------------------------- #
# The three-step lifecycle
# --------------------------------------------------------------------------- #


def test_assignment_created_lands_in_pending() -> None:
    state = project_task([created(1), assigned(2, "ASG-1")])

    assignment = state.assignment("ASG-1")
    assert assignment is not None
    assert assignment.status is AssignmentStatus.PENDING
    assert assignment.workspace_id is None
    assert assignment.execution_id is None
    # Declaring work does not start the task.
    assert state.status is TaskStatus.CREATED


def test_preparing_a_workspace_makes_the_assignment_ready() -> None:
    state = project_task(
        [created(1), assigned(2, "ASG-1"), prepared(3, "WS-1", assignment="ASG-1")]
    )

    assignment = state.assignment("ASG-1")
    workspace = state.workspace("WS-1")
    assert assignment is not None
    assert workspace is not None
    assert assignment.status is AssignmentStatus.READY
    assert assignment.workspace_id == "WS-1"
    assert workspace.active_assignment_id == "ASG-1"
    assert workspace.assignment_ids == ["ASG-1"]
    assert workspace.status is WorkspaceStatus.READY
    assert workspace.base_commit == BASE


def test_starting_moves_ready_to_running() -> None:
    state = project_task(lifecycle())

    assignment = state.assignment("ASG-1")
    assert assignment is not None
    assert assignment.status is AssignmentStatus.RUNNING
    assert assignment.execution_id == "EXE-ASG-1"
    assert assignment.workspace_id == "WS-1"
    assert state.status is TaskStatus.ACTIVE


def test_the_same_events_always_produce_the_same_state() -> None:
    assert project_task(lifecycle()) == project_task(lifecycle())


def test_a_phase_two_log_without_assignment_created_still_projects() -> None:
    """Logs written before this phase remain readable."""
    state = project_task([created(1), activated(2), started(3, "ASG-1")])

    assignment = state.assignment("ASG-1")
    assert assignment is not None
    assert assignment.status is AssignmentStatus.RUNNING
    assert assignment.workspace_id is None
    assert state.workspaces == []


# --------------------------------------------------------------------------- #
# Parallel assignments
# --------------------------------------------------------------------------- #


def test_two_assignments_get_separate_workspaces() -> None:
    state = project_task(
        [
            created(1),
            assigned(2, "ASG-BACK"),
            assigned(3, "ASG-FRONT"),
            prepared(4, "WS-1", assignment="ASG-BACK"),
            prepared(5, "WS-2", assignment="ASG-FRONT"),
        ]
    )

    first = state.workspace("WS-1")
    second = state.workspace("WS-2")
    assert first is not None
    assert second is not None
    assert first.worktree_path != second.worktree_path
    assert first.branch_name != second.branch_name
    assert first.active_assignment_id == "ASG-BACK"
    assert second.active_assignment_id == "ASG-FRONT"
    assert len(state.live_workspaces) == 2


# --------------------------------------------------------------------------- #
# Handoff reuses the workspace
# --------------------------------------------------------------------------- #


def test_a_handoff_keeps_the_same_workspace_and_branch() -> None:
    history = [
        *lifecycle(),
        checkpointed(6, "CP-1", "ASG-1"),
        handed_off(7, source="ASG-1", target="ASG-2", checkpoint="CP-1", workspace="WS-1"),
    ]

    state = project_task(history)
    source = state.assignment("ASG-1")
    target = state.assignment("ASG-2")
    workspace = state.workspace("WS-1")

    assert source is not None
    assert target is not None
    assert workspace is not None
    assert source.status is AssignmentStatus.HANDED_OFF
    assert target.status is AssignmentStatus.READY
    # Same line of work: one workspace, one branch, no second worktree.
    assert target.workspace_id == "WS-1"
    assert source.workspace_id == "WS-1"
    assert len(state.live_workspaces) == 1
    assert workspace.active_assignment_id == "ASG-2"
    assert workspace.assignment_ids == ["ASG-1", "ASG-2"]


def test_a_handoff_onto_a_removed_workspace_is_rejected() -> None:
    history = [
        *lifecycle(),
        checkpointed(6, "CP-1", "ASG-1"),
        removed(7, "WS-1"),
        handed_off(8, source="ASG-1", target="ASG-2", checkpoint="CP-1", workspace="WS-1"),
    ]

    with pytest.raises(InvalidTransitionError, match="was removed"):
        project_task(history)


# --------------------------------------------------------------------------- #
# Removal
# --------------------------------------------------------------------------- #


def test_removing_a_workspace_marks_it_and_frees_the_assignment() -> None:
    state = project_task([*lifecycle(), removed(6, "WS-1")])

    workspace = state.workspace("WS-1")
    assert workspace is not None
    assert workspace.status is WorkspaceStatus.REMOVED
    assert workspace.is_removed
    assert workspace.active_assignment_id is None
    assert workspace.removed_at is not None
    assert state.live_workspaces == ()
    # The assignment and its history survive.
    assert state.assignment("ASG-1") is not None


def test_branch_deletion_is_recorded() -> None:
    state = project_task([*lifecycle(), removed(6, "WS-1", branch_deleted=True)])

    workspace = state.workspace("WS-1")
    assert workspace is not None
    assert workspace.branch_deleted


def test_removing_twice_is_rejected() -> None:
    with pytest.raises(InvalidTransitionError, match="already removed"):
        project_task([*lifecycle(), removed(6, "WS-1"), removed(7, "WS-1")])


def test_removing_an_unknown_workspace_is_rejected() -> None:
    with pytest.raises(InvalidTransitionError, match="does not exist"):
        project_task([*lifecycle(), removed(6, "WS-9")])


# --------------------------------------------------------------------------- #
# Rejected histories
# --------------------------------------------------------------------------- #


def test_a_duplicated_assignment_is_rejected() -> None:
    with pytest.raises(InvalidTransitionError, match="already exists"):
        project_task([created(1), assigned(2, "ASG-1"), assigned(3, "ASG-1")])


def test_a_duplicated_workspace_is_rejected() -> None:
    history = [
        created(1),
        assigned(2, "ASG-1"),
        prepared(3, "WS-1", assignment="ASG-1"),
        prepared(4, "WS-1", assignment="ASG-1"),
    ]

    with pytest.raises(InvalidTransitionError, match="WS-1 already exists"):
        project_task(history)


def test_a_workspace_for_an_unknown_assignment_is_rejected() -> None:
    with pytest.raises(InvalidTransitionError, match="does not exist"):
        project_task([created(1), prepared(2, "WS-1", assignment="ASG-9")])


def test_a_second_integration_workspace_is_rejected() -> None:
    history = [
        created(1),
        prepared(2, "WS-1", kind=WorkspaceKind.INTEGRATION),
        prepared(3, "WS-2", kind=WorkspaceKind.INTEGRATION),
    ]

    with pytest.raises(InvalidTransitionError, match="already has an integration workspace"):
        project_task(history)


def test_an_integration_workspace_needs_no_assignment() -> None:
    state = project_task([created(1), prepared(2, "WS-INT", kind=WorkspaceKind.INTEGRATION)])

    workspace = state.integration_workspace
    assert workspace is not None
    assert workspace.id == "WS-INT"
    assert workspace.active_assignment_id is None
    assert state.assignments == []


def test_a_removed_integration_workspace_allows_another() -> None:
    state = project_task(
        [
            created(1),
            prepared(2, "WS-A", kind=WorkspaceKind.INTEGRATION),
            removed(3, "WS-A"),
            prepared(4, "WS-B", kind=WorkspaceKind.INTEGRATION),
        ]
    )

    assert state.integration_workspace is not None
    assert state.integration_workspace.id == "WS-B"


def test_starting_a_running_assignment_is_rejected() -> None:
    with pytest.raises(InvalidTransitionError, match="only a PENDING or READY"):
        project_task([*lifecycle(), started(6, "ASG-1", workspace="WS-1")])


def test_workspace_for_lookup() -> None:
    state = project_task(lifecycle())

    workspace = state.workspace_for("ASG-1")
    assert workspace is not None
    assert workspace.id == "WS-1"
    assert state.workspace_for("ASG-9") is None
