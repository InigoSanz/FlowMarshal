"""Readiness: derived from the current state of the dependencies, never stored."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from flowmarshal.domain.assignments import Assignment, AssignmentStatus
from flowmarshal.domain.readiness import AssignmentReadiness, evaluate_readiness

CREATED_AT = datetime(2026, 8, 6, 11, 0, tzinfo=UTC)
TASK_ID = "FM-20260806-00000001"


def assignment(
    assignment_id: str,
    *,
    status: AssignmentStatus = AssignmentStatus.PENDING,
    depends_on: list[str] | None = None,
    workspace_id: str | None = "WS-00000001",
) -> Assignment:
    return Assignment(
        assignment_id=assignment_id,
        task_id=TASK_ID,
        agent_id="fake",
        status=status,
        created_at=CREATED_AT,
        updated_at=CREATED_AT,
        workspace_id=workspace_id,
        depends_on=depends_on or [],
    )


def evaluate(target: Assignment, *others: Assignment):
    lookup = {item.assignment_id: item for item in (target, *others)}
    return evaluate_readiness(target, lookup)


def test_an_assignment_with_a_workspace_and_no_dependencies_is_ready() -> None:
    report = evaluate(assignment("ASG-00000001"))

    assert report.readiness is AssignmentReadiness.READY_TO_START
    assert report.can_start
    assert report.pending_dependencies == ()


def test_without_a_workspace_it_is_merely_unprepared() -> None:
    report = evaluate(assignment("ASG-00000001", workspace_id=None))

    assert report.readiness is AssignmentReadiness.NOT_PREPARED
    assert not report.can_start
    assert "workspace" in report.detail


def test_a_pending_dependency_blocks_the_start() -> None:
    dependency = assignment("ASG-00000001", status=AssignmentStatus.RUNNING)
    target = assignment("ASG-00000002", depends_on=["ASG-00000001"])

    report = evaluate(target, dependency)

    assert report.readiness is AssignmentReadiness.WAITING_FOR_DEPENDENCIES
    assert report.pending_dependencies == (("ASG-00000001", "RUNNING"),)
    assert report.satisfied_dependencies == ()


def test_only_completion_satisfies_a_dependency() -> None:
    """A handoff moves the work along; it does not finish it."""
    handed_off = assignment("ASG-00000001", status=AssignmentStatus.HANDED_OFF)
    target = assignment("ASG-00000002", depends_on=["ASG-00000001"])

    report = evaluate(target, handed_off)

    assert report.readiness is AssignmentReadiness.WAITING_FOR_DEPENDENCIES
    assert report.pending_dependencies == (("ASG-00000001", "HANDED_OFF"),)


def test_a_completed_dependency_unblocks() -> None:
    done = assignment("ASG-00000001", status=AssignmentStatus.COMPLETED)
    target = assignment("ASG-00000002", depends_on=["ASG-00000001"])

    report = evaluate(target, done)

    assert report.readiness is AssignmentReadiness.READY_TO_START
    assert report.satisfied_dependencies == ("ASG-00000001",)


def test_partially_satisfied_dependencies_are_reported_in_full() -> None:
    done = assignment("ASG-00000001", status=AssignmentStatus.COMPLETED)
    waiting = assignment("ASG-00000002", status=AssignmentStatus.PENDING)
    target = assignment("ASG-00000003", depends_on=["ASG-00000001", "ASG-00000002"])

    report = evaluate(target, done, waiting)

    assert report.satisfied_dependencies == ("ASG-00000001",)
    assert report.pending_dependencies == (("ASG-00000002", "PENDING"),)


def test_a_dependency_that_does_not_exist_blocks_rather_than_being_ignored() -> None:
    target = assignment("ASG-00000002", depends_on=["ASG-DELETED"])

    report = evaluate(target)

    assert report.readiness is AssignmentReadiness.WAITING_FOR_DEPENDENCIES
    assert report.missing_dependencies == ("ASG-DELETED",)
    assert report.pending_dependencies == (("ASG-DELETED", "UNKNOWN"),)


def test_a_running_assignment_is_not_startable_again() -> None:
    report = evaluate(assignment("ASG-00000001", status=AssignmentStatus.RUNNING))

    assert report.readiness is AssignmentReadiness.ALREADY_RUNNING


@pytest.mark.parametrize(
    "status",
    [
        AssignmentStatus.COMPLETED,
        AssignmentStatus.FAILED,
        AssignmentStatus.HANDED_OFF,
        AssignmentStatus.CANCELLED,
    ],
)
def test_terminal_wins_over_every_other_reason(status: AssignmentStatus) -> None:
    report = evaluate(
        assignment("ASG-00000002", status=status, depends_on=["ASG-MISSING"], workspace_id=None)
    )

    assert report.readiness is AssignmentReadiness.TERMINAL
    assert status.value in report.detail
