"""Read-only use cases for workspaces.

Every view pairs what FlowMarshal recorded with what Git currently reports,
because those can differ and the difference is the interesting part.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from flowmarshal.application.dependencies import TaskServices
from flowmarshal.application.reconcile_workspaces import ReconcileWorkspacesService
from flowmarshal.domain.assignments import Assignment
from flowmarshal.domain.git import GitFileChange, GitWorktree
from flowmarshal.domain.tasks import CheckpointRef, TaskSpec, TaskState
from flowmarshal.domain.workspaces import Workspace, WorkspaceStatus
from flowmarshal.errors import FlowMarshalError, WorkspaceNotFoundError
from flowmarshal.storage.workspace_paths import WorkspacePathPolicy, same_path

__all__ = ["ListWorkspacesService", "ShowWorkspaceService", "WorkspaceDetail", "WorkspaceView"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class WorkspaceView:
    """One row of ``flowmarshal workspace list``."""

    workspace: Workspace
    git: GitWorktree | None
    """What git reports at that path, or ``None`` when it knows nothing."""

    observed_status: WorkspaceStatus
    """Reality, which can differ from the recorded status."""

    pending_changes: int = 0
    active_agent_id: str | None = None

    @property
    def exists(self) -> bool:
        """True when git confirms the worktree."""
        return self.git is not None

    @property
    def is_dirty(self) -> bool:
        """True when the worktree has uncommitted entries."""
        return self.pending_changes > 0

    @property
    def branch_matches(self) -> bool:
        """True when git's branch agrees with the recorded one."""
        return self.git is None or self.git.branch == self.workspace.branch_name


@dataclass(frozen=True, slots=True)
class WorkspaceDetail:
    """Everything ``flowmarshal workspace show`` renders."""

    view: WorkspaceView
    spec: TaskSpec
    assignments: tuple[Assignment, ...]
    checkpoints: tuple[CheckpointRef, ...]
    changes: tuple[GitFileChange, ...]
    divergences: tuple[str, ...]


class ListWorkspacesService:
    """Summarises the workspaces of a task against Git."""

    __slots__ = ("_paths", "_services")

    def __init__(self, services: TaskServices, *, paths: WorkspacePathPolicy) -> None:
        self._services = services
        self._paths = paths

    async def execute(
        self, task_id: str, *, include_removed: bool = False
    ) -> tuple[WorkspaceView, ...]:
        """Return one view per workspace.

        Raises:
            TaskNotFoundError: The task does not exist.
        """
        services = self._services
        spec = await services.repository.load_spec(task_id)
        state = await services.project(task_id)

        worktrees = await self._safe_worktrees(spec)
        candidates = state.workspaces if include_removed else list(state.live_workspaces)

        views: list[WorkspaceView] = []
        for workspace in candidates:
            views.append(await self._view(workspace, worktrees, state))
        return tuple(views)

    async def _safe_worktrees(self, spec: TaskSpec) -> tuple[GitWorktree, ...]:
        try:
            return await self._services.git.list_worktrees(spec.repository.root)
        except FlowMarshalError:
            logger.warning("Could not list worktrees of %s", spec.repository.root, exc_info=True)
            return ()

    async def _view(
        self,
        workspace: Workspace,
        worktrees: tuple[GitWorktree, ...],
        state: TaskState,
    ) -> WorkspaceView:
        found = next(
            (item for item in worktrees if same_path(item.path, workspace.worktree_path)), None
        )
        pending = 0
        observed = workspace.status

        if workspace.is_removed:
            observed = WorkspaceStatus.REMOVED
        elif found is None:
            observed = WorkspaceStatus.MISSING
        else:
            try:
                pending = len(await self._services.git.status_changes(workspace.worktree_path))
            except FlowMarshalError:
                logger.warning(
                    "Could not read the status of %s", workspace.worktree_path, exc_info=True
                )
                observed = WorkspaceStatus.ERROR
            else:
                observed = WorkspaceStatus.DIRTY if pending else WorkspaceStatus.READY

        agent_id: str | None = None
        if workspace.active_assignment_id is not None:
            assignment = state.assignment(workspace.active_assignment_id)
            if assignment is not None:
                agent_id = assignment.agent_id

        return WorkspaceView(
            workspace=workspace,
            git=found,
            observed_status=observed,
            pending_changes=pending,
            active_agent_id=agent_id,
        )


class ShowWorkspaceService:
    """Assembles the full picture of one workspace."""

    __slots__ = ("_listing", "_paths", "_services")

    def __init__(self, services: TaskServices, *, paths: WorkspacePathPolicy) -> None:
        self._services = services
        self._paths = paths
        self._listing = ListWorkspacesService(services, paths=paths)

    async def execute(self, task_id: str, workspace_id: str) -> WorkspaceDetail:
        """Load a workspace with its assignments, checkpoints and Git state.

        Raises:
            TaskNotFoundError: The task does not exist.
            WorkspaceNotFoundError: The workspace does not belong to the task.
        """
        services = self._services
        spec = await services.repository.load_spec(task_id)
        state = await services.project(task_id)

        workspace = state.workspace(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(
                workspace_id, task_id, tuple(item.id for item in state.workspaces)
            )

        views = await self._listing.execute(task_id, include_removed=True)
        view = next(item for item in views if item.workspace.id == workspace_id)

        assignments = tuple(item for item in state.assignments if item.workspace_id == workspace_id)
        checkpoints = tuple(
            item
            for item in state.checkpoints
            if any(item.assignment_id == a.assignment_id for a in assignments)
        )

        changes: tuple[GitFileChange, ...] = ()
        if view.exists:
            try:
                changes = await services.git.status_changes(workspace.worktree_path)
            except FlowMarshalError:
                logger.warning(
                    "Could not read the status of %s", workspace.worktree_path, exc_info=True
                )

        report = await ReconcileWorkspacesService(services, paths=self._paths).execute(task_id)
        divergences = tuple(
            item.detail for item in report.divergences if item.workspace_id == workspace_id
        )

        return WorkspaceDetail(
            view=view,
            spec=spec,
            assignments=assignments,
            checkpoints=checkpoints,
            changes=changes,
            divergences=divergences,
        )
