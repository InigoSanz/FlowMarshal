"""Whether an assignment may start.

Derived, never stored. The assignment records its dependency **edges**; whether
those are satisfied is a question about the current state, and caching the
answer would let it drift the moment a dependency moves.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from flowmarshal.domain.assignments import Assignment, AssignmentStatus

__all__ = ["AssignmentReadiness", "ReadinessReport", "evaluate_readiness"]

#: A dependency counts as satisfied only when it actually finished. HANDED_OFF
#: means the work moved on, not that it is done.
SATISFYING_STATUSES: frozenset[AssignmentStatus] = frozenset({AssignmentStatus.COMPLETED})


class AssignmentReadiness(StrEnum):
    """What stands between an assignment and being started."""

    READY_TO_START = "READY_TO_START"
    WAITING_FOR_DEPENDENCIES = "WAITING_FOR_DEPENDENCIES"
    NOT_PREPARED = "NOT_PREPARED"
    """No workspace yet."""

    ALREADY_RUNNING = "ALREADY_RUNNING"
    TERMINAL = "TERMINAL"
    """Completed, failed, handed off or cancelled."""


@dataclass(frozen=True, slots=True)
class ReadinessReport:
    """The verdict, with the reasons behind it."""

    assignment_id: str
    readiness: AssignmentReadiness
    pending_dependencies: tuple[tuple[str, str], ...] = ()
    """``(assignment id, its current status)`` for each unfinished dependency."""

    satisfied_dependencies: tuple[str, ...] = ()
    missing_dependencies: tuple[str, ...] = ()
    """Dependencies whose assignment is not in the task at all."""

    detail: str = ""

    @property
    def can_start(self) -> bool:
        """True when nothing blocks a start."""
        return self.readiness is AssignmentReadiness.READY_TO_START


def evaluate_readiness(
    assignment: Assignment,
    lookup: dict[str, Assignment],
) -> ReadinessReport:
    """Decide whether ``assignment`` can be started right now.

    Args:
        assignment: The assignment being considered.
        lookup: Every assignment of the task, keyed by id.

    The order of the checks is the order a user would ask them in: is it already
    over, is it already going, does it have somewhere to work, and only then are
    its dependencies done.
    """
    if assignment.is_terminal:
        return ReadinessReport(
            assignment_id=assignment.assignment_id,
            readiness=AssignmentReadiness.TERMINAL,
            detail=f"the assignment is {assignment.status.value}",
        )

    if assignment.status is AssignmentStatus.RUNNING:
        return ReadinessReport(
            assignment_id=assignment.assignment_id,
            readiness=AssignmentReadiness.ALREADY_RUNNING,
            detail="an execution is already in progress",
        )

    pending: list[tuple[str, str]] = []
    satisfied: list[str] = []
    missing: list[str] = []

    for dependency_id in assignment.depends_on:
        dependency = lookup.get(dependency_id)
        if dependency is None:
            missing.append(dependency_id)
            pending.append((dependency_id, "UNKNOWN"))
        elif dependency.status in SATISFYING_STATUSES:
            satisfied.append(dependency_id)
        else:
            pending.append((dependency_id, dependency.status.value))

    if pending:
        return ReadinessReport(
            assignment_id=assignment.assignment_id,
            readiness=AssignmentReadiness.WAITING_FOR_DEPENDENCIES,
            pending_dependencies=tuple(pending),
            satisfied_dependencies=tuple(satisfied),
            missing_dependencies=tuple(missing),
            detail=f"{len(pending)} dependency(ies) have not completed",
        )

    if assignment.workspace_id is None:
        return ReadinessReport(
            assignment_id=assignment.assignment_id,
            readiness=AssignmentReadiness.NOT_PREPARED,
            satisfied_dependencies=tuple(satisfied),
            detail="no workspace has been prepared",
        )

    return ReadinessReport(
        assignment_id=assignment.assignment_id,
        readiness=AssignmentReadiness.READY_TO_START,
        satisfied_dependencies=tuple(satisfied),
    )
