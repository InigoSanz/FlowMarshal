"""Assignments: one agent's share of a task.

An assignment is the unit that gets started, checkpointed and handed off. It is
deliberately distinct from the task: a task can outlive many assignments.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from flowmarshal.domain.clock import UtcDatetime
from flowmarshal.domain.path_claims import PathClaim

__all__ = [
    "TERMINAL_ASSIGNMENT_STATUSES",
    "TRANSFERABLE_ASSIGNMENT_STATUSES",
    "Assignment",
    "AssignmentStatus",
]


class AssignmentStatus(StrEnum):
    """Lifecycle of a single agent's assignment."""

    PENDING = "PENDING"
    """Created, but its dependencies are not satisfied yet."""

    READY = "READY"
    """Can be started. This is where a handoff target lands."""

    RUNNING = "RUNNING"
    """An agent execution is in progress."""

    WAITING_FOR_USER = "WAITING_FOR_USER"
    """Blocked on a human decision."""

    COMPLETED = "COMPLETED"
    """Finished its work. Never set by a handoff."""

    FAILED = "FAILED"
    BLOCKED = "BLOCKED"

    BLOCKED_QUOTA = "BLOCKED_QUOTA"
    """The agent hit a usage limit. Detected automatically from phase 5."""

    HANDED_OFF = "HANDED_OFF"
    """Its work was transferred to another assignment."""

    CANCELLED = "CANCELLED"


#: Statuses from which no further transition is allowed.
TERMINAL_ASSIGNMENT_STATUSES: frozenset[AssignmentStatus] = frozenset(
    {
        AssignmentStatus.COMPLETED,
        AssignmentStatus.FAILED,
        AssignmentStatus.HANDED_OFF,
        AssignmentStatus.CANCELLED,
    }
)

#: Statuses a handoff may transfer away from. Everything non-terminal qualifies:
#: an agent can be relieved while running, waiting or blocked.
TRANSFERABLE_ASSIGNMENT_STATUSES: frozenset[AssignmentStatus] = frozenset(
    {
        AssignmentStatus.PENDING,
        AssignmentStatus.READY,
        AssignmentStatus.RUNNING,
        AssignmentStatus.WAITING_FOR_USER,
        AssignmentStatus.BLOCKED,
        AssignmentStatus.BLOCKED_QUOTA,
    }
)


class Assignment(BaseModel):
    """One agent's assignment within a task.

    Part of the projected :class:`~flowmarshal.domain.tasks.TaskState`, so it is
    rebuilt from events rather than mutated in place.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    assignment_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    status: AssignmentStatus
    created_at: UtcDatetime
    updated_at: UtcDatetime

    execution_id: str | None = None
    """Identifier of the agent execution, when one has been started."""

    workspace_id: str | None = None
    """Isolated worktree this assignment works in.

    Shared with the assignments it succeeds: a handoff continues the same line
    of work, in the same workspace, on the same branch (ADR-0009).
    """

    predecessor_assignment_id: str | None = None
    """The assignment this one took over from, for handoff targets."""

    predecessor_agent_id: str | None = None
    source_checkpoint_id: str | None = None
    """Checkpoint that carries the context handed over."""

    handoff_reason: str | None = None

    # -- planning provenance, absent on manually created assignments ------- #

    plan_id: str | None = None
    plan_revision: int | None = None
    plan_assignment_key: str | None = None
    role: str = ""
    """What the plan asked this agent to be: implementation, review, docs..."""

    goal: str = ""
    """What the plan asked it to achieve, carried so a briefing can be built
    without reopening the plan artefact."""
    """The key this assignment had in the plan, kept so a materialised
    assignment can be traced back to the proposal it came from."""

    depends_on: list[str] = Field(default_factory=list)
    """Real assignment ids that must complete first.

    Only the edges are stored. Whether an assignment may start is *derived*
    from the state of these, never cached, so it cannot drift.
    """

    path_claims: list[PathClaim] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    verification_checks: list[str] = Field(default_factory=list)

    completion_summary: str | None = None
    """What the assignment reported on completion."""

    @property
    def is_planned(self) -> bool:
        """True when this assignment was materialised from an approved plan."""
        return self.plan_id is not None

    @property
    def is_terminal(self) -> bool:
        """True when no further transition is allowed."""
        return self.status in TERMINAL_ASSIGNMENT_STATUSES

    @property
    def is_transferable(self) -> bool:
        """True when this assignment may be handed off to another agent."""
        return self.status in TRANSFERABLE_ASSIGNMENT_STATUSES
