"""Workspaces: the isolation boundary of a line of work.

A workspace is a Git worktree on its own branch. It is a *separate entity from
an assignment* because several consecutive assignments share one: a handoff
means another session continues the same work, not that a new line of work
started (ADR-0009).

Two independent lines of work never share a modifiable workspace.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from flowmarshal.domain.clock import UtcDatetime

__all__ = [
    "WORKSPACE_SCHEMA_VERSION",
    "Workspace",
    "WorkspaceKind",
    "WorkspaceStatus",
]

WORKSPACE_SCHEMA_VERSION = 1


class WorkspaceKind(StrEnum):
    """What a workspace is for."""

    ASSIGNMENT = "ASSIGNMENT"
    """Where an agent works. One branch, one worktree, one line of work."""

    INTEGRATION = "INTEGRATION"
    """Where agent branches will be merged in phase 7. At most one per task."""


class WorkspaceStatus(StrEnum):
    """Where a workspace stands.

    ``PREPARING``, ``READY`` and ``REMOVED`` come from the event log: they are
    what FlowMarshal *intended*. ``DIRTY``, ``MISSING``, ``ORPHANED`` and
    ``ERROR`` are observations about the real repository, produced by
    reconciliation, because Git is the authority on whether a worktree exists.
    """

    PREPARING = "PREPARING"
    READY = "READY"
    DIRTY = "DIRTY"
    """Has uncommitted changes. Refuses removal without ``--force``."""

    MISSING = "MISSING"
    """Recorded in the log, absent from Git."""

    ORPHANED = "ORPHANED"
    """Present in Git, unknown to the log."""

    REMOVED = "REMOVED"
    ERROR = "ERROR"


#: Statuses after which a workspace accepts no further operation.
TERMINAL_WORKSPACE_STATUSES: frozenset[WorkspaceStatus] = frozenset({WorkspaceStatus.REMOVED})


class Workspace(BaseModel):
    """One isolated Git worktree owned by FlowMarshal.

    Part of the projected task state and also persisted as
    ``workspaces/<id>.yaml``. The YAML copy is auxiliary: the event log remains
    canonical for intent, and ``git worktree list`` for existence.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = WORKSPACE_SCHEMA_VERSION
    id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    kind: WorkspaceKind = WorkspaceKind.ASSIGNMENT

    repository_root: Path
    """Main checkout the worktree belongs to. Never modified by FlowMarshal."""

    worktree_path: Path
    branch_name: str = Field(min_length=1)

    base_commit: str = Field(min_length=1)
    """Full sha the worktree was created from.

    Taken from the task contract, not from wherever the base branch happens to
    point now: a task started last week must still branch from where it began.
    """

    created_at: UtcDatetime
    assignment_ids: list[str] = Field(default_factory=list)
    """Every assignment that has used this workspace, oldest first."""

    active_assignment_id: str | None = None
    """The assignment currently responsible for it, if any."""

    status: WorkspaceStatus = WorkspaceStatus.READY
    removed_at: UtcDatetime | None = None
    branch_deleted: bool = False

    @property
    def is_removed(self) -> bool:
        """True when this workspace has been retired."""
        return self.status is WorkspaceStatus.REMOVED

    @property
    def short_id(self) -> str:
        """Identifier without its ``WS-`` prefix, lowercased."""
        return self.id.removeprefix("WS-").lower()
