"""Task contract and projected state.

Two distinct things share the word "task":

``TaskSpec``
    The contract the user wrote, persisted as ``task.yaml``. Immutable once
    created.
``TaskState``
    A projection of ``events.jsonl``, cached as ``state.yaml``. Always
    rebuildable, never authoritative.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from flowmarshal.domain.assignments import Assignment
from flowmarshal.domain.clock import UtcDatetime
from flowmarshal.domain.plans import PlanStatus, TaskPlan
from flowmarshal.domain.runs import ExecutionSummary
from flowmarshal.domain.workspaces import Workspace, WorkspaceKind

__all__ = [
    "CheckpointRef",
    "RepositoryRef",
    "TaskSpec",
    "TaskState",
    "TaskStatus",
]

#: Bumped when the on-disk shape of task.yaml or state.yaml changes
#: incompatibly. Readers refuse anything they do not know.
TASK_SCHEMA_VERSION = 1


class TaskStatus(StrEnum):
    """Lifecycle of the task as a whole."""

    CREATED = "CREATED"
    """Contract exists, no assignment started yet."""

    ACTIVE = "ACTIVE"
    """At least one assignment has been started."""

    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


#: Statuses after which the task accepts no further work.
TERMINAL_TASK_STATUSES: frozenset[TaskStatus] = frozenset(
    {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}
)


class RepositoryRef(BaseModel):
    """The repository state a task was created against."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    root: Path
    base_branch: str | None = None
    """``None`` on a detached HEAD."""

    base_commit: str | None = None
    """Full HEAD sha, ``None`` when the repository has no commit yet."""


class TaskSpec(BaseModel):
    """The user's contract for a task. Immutable after creation.

    Persisted verbatim as ``task.yaml`` so that a handoff months later can show
    the next agent what was actually asked for, not a summary of it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = TASK_SCHEMA_VERSION
    id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    description: str | None = None
    created_at: UtcDatetime
    repository: RepositoryRef
    acceptance_criteria: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)


class CheckpointRef(BaseModel):
    """Pointer to a checkpoint, held in the projected state.

    The manifest itself stays on disk: state.yaml is a summary, not a mirror.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    checkpoint_id: str
    assignment_id: str
    agent_id: str
    created_at: UtcDatetime
    branch: str | None = None
    head_commit: str | None = None
    is_dirty: bool = False


class TaskState(BaseModel):
    """Projection of the event log. Rebuildable at any time.

    ``last_sequence`` is what makes staleness detectable: comparing it against
    the last event in the log is cheaper than reprojecting everything.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = TASK_SCHEMA_VERSION
    task_id: str = Field(min_length=1)
    title: str = ""
    status: TaskStatus = TaskStatus.CREATED
    created_at: UtcDatetime
    updated_at: UtcDatetime
    last_sequence: int = Field(default=0, ge=0)
    assignments: list[Assignment] = Field(default_factory=list)
    checkpoints: list[CheckpointRef] = Field(default_factory=list)
    workspaces: list[Workspace] = Field(default_factory=list)
    plans: list[TaskPlan] = Field(default_factory=list)
    executions: list[ExecutionSummary] = Field(default_factory=list)
    """One entry per launched process, oldest first (phase 5)."""

    def assignment(self, assignment_id: str) -> Assignment | None:
        """Return the assignment with that id, or ``None``."""
        for candidate in self.assignments:
            if candidate.assignment_id == assignment_id:
                return candidate
        return None

    def workspace(self, workspace_id: str) -> Workspace | None:
        """Return the workspace with that id, or ``None``."""
        for candidate in self.workspaces:
            if candidate.id == workspace_id:
                return candidate
        return None

    def workspace_for(self, assignment_id: str) -> Workspace | None:
        """Return the workspace an assignment works in, or ``None``."""
        assignment = self.assignment(assignment_id)
        if assignment is None or assignment.workspace_id is None:
            return None
        return self.workspace(assignment.workspace_id)

    @property
    def live_workspaces(self) -> tuple[Workspace, ...]:
        """Workspaces that have not been removed."""
        return tuple(item for item in self.workspaces if not item.is_removed)

    def plan(self, plan_id: str) -> TaskPlan | None:
        """Return the plan with that id, or ``None``."""
        for candidate in self.plans:
            if candidate.plan_id == plan_id:
                return candidate
        return None

    @property
    def approved_plan(self) -> TaskPlan | None:
        """The approved plan, of which a task has at most one."""
        for candidate in self.plans:
            if candidate.status is PlanStatus.APPROVED:
                return candidate
        return None

    @property
    def integration_workspace(self) -> Workspace | None:
        """The active integration workspace, of which there is at most one."""
        for candidate in self.live_workspaces:
            if candidate.kind is WorkspaceKind.INTEGRATION:
                return candidate
        return None

    def checkpoint(self, checkpoint_id: str) -> CheckpointRef | None:
        """Return the checkpoint reference with that id, or ``None``."""
        for candidate in self.checkpoints:
            if candidate.checkpoint_id == checkpoint_id:
                return candidate
        return None

    @property
    def latest_checkpoint(self) -> CheckpointRef | None:
        """Most recently created checkpoint, or ``None``."""
        return self.checkpoints[-1] if self.checkpoints else None

    def execution(self, execution_id: str) -> ExecutionSummary | None:
        """Return the execution summary with that id, or ``None``."""
        for candidate in self.executions:
            if candidate.execution_id == execution_id:
                return candidate
        return None

    def executions_of(self, assignment_id: str) -> tuple[ExecutionSummary, ...]:
        """Every execution launched against an assignment, oldest first."""
        return tuple(item for item in self.executions if item.assignment_id == assignment_id)

    def latest_execution(self, assignment_id: str) -> ExecutionSummary | None:
        """Most recent execution of an assignment, or ``None``."""
        found = self.executions_of(assignment_id)
        return found[-1] if found else None

    @property
    def running_executions(self) -> tuple[ExecutionSummary, ...]:
        """Executions the log still believes are alive."""
        return tuple(item for item in self.executions if item.is_running)

    def last_session_for(self, assignment_id: str) -> str | None:
        """Most recent provider session id recorded for an assignment.

        Used to continue a turn natively instead of starting a new session.
        """
        for candidate in reversed(self.executions_of(assignment_id)):
            if candidate.session_id:
                return candidate.session_id
        return None

    @property
    def active_assignments(self) -> tuple[Assignment, ...]:
        """Assignments that have not reached a terminal status."""
        return tuple(item for item in self.assignments if not item.is_terminal)
