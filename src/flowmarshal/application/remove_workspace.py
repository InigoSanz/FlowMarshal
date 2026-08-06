"""Use case: retire a worktree.

The most destructive operation in FlowMarshal, and the one written most
defensively. Three rules shape it:

* **Git does the deleting.** ``git worktree remove`` validates that the path
  really is one of its worktrees. FlowMarshal never calls a recursive delete on
  a path it was handed.
* **Nothing is discarded silently.** A worktree with uncommitted work is
  refused unless ``--force`` says the loss is acceptable.
* **Branches survive.** Removing a workspace frees a directory; the commits stay
  reachable unless ``--delete-branch`` is asked for separately.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from flowmarshal.application.dependencies import TaskServices
from flowmarshal.domain.branch_policy import BranchNamePolicy
from flowmarshal.domain.events import WorkspaceRemovedPayload
from flowmarshal.domain.tasks import TaskSpec, TaskState
from flowmarshal.domain.workspaces import Workspace
from flowmarshal.errors import (
    BranchProtectedError,
    FlowMarshalError,
    GitCommandError,
    WorkspaceDirtyError,
    WorkspaceError,
    WorkspaceNotFoundError,
)
from flowmarshal.storage.workspace_paths import WorkspacePathPolicy, same_path

__all__ = [
    "PROTECTED_BRANCHES",
    "RemoveWorkspaceService",
    "RemovedWorkspace",
    "ensure_branch_is_deletable",
]

logger = logging.getLogger(__name__)

#: Never candidates for deletion, whatever the flags say.
PROTECTED_BRANCHES = frozenset({"main", "master", "trunk", "develop", "HEAD"})


def ensure_branch_is_deletable(
    branch: str,
    *,
    policy: BranchNamePolicy,
    base_branch: str | None,
    checked_out_at: Path | None,
    other_users: tuple[str, ...] = (),
) -> None:
    """Refuse to delete a branch unless every guard agrees.

    Extracted as a plain function so the guard can be exercised directly: it is
    the last thing standing between ``--delete-branch`` and losing commits.

    Raises:
        BranchProtectedError: One of the guards refused.
    """
    if not policy.owns(branch):
        raise BranchProtectedError(
            branch, "it is outside the FlowMarshal namespace, so it was not created here"
        )
    if branch in PROTECTED_BRANCHES:
        raise BranchProtectedError(branch, "it is a protected branch")
    if base_branch is not None and branch == base_branch:
        raise BranchProtectedError(branch, "it is the base branch of the task")
    if checked_out_at is not None:
        raise BranchProtectedError(branch, f"it is still checked out in {checked_out_at}")
    if other_users:
        raise BranchProtectedError(branch, f"workspace {other_users[0]} also uses it")


@dataclass(frozen=True, slots=True)
class RemovedWorkspace:
    """Outcome of retiring a workspace."""

    workspace: Workspace
    state: TaskState
    branch_deleted: bool
    branch_name: str
    forced: bool
    pending_changes: int
    branch_kept_reason: str | None = None


class RemoveWorkspaceService:
    """Validates, removes through Git, then records."""

    __slots__ = ("_branches", "_paths", "_services")

    def __init__(
        self,
        services: TaskServices,
        *,
        paths: WorkspacePathPolicy,
        branches: BranchNamePolicy | None = None,
    ) -> None:
        self._services = services
        self._paths = paths
        self._branches = branches or BranchNamePolicy()

    async def execute(
        self,
        task_id: str,
        workspace_id: str,
        *,
        force: bool = False,
        delete_branch: bool = False,
        reason: str | None = None,
    ) -> RemovedWorkspace:
        """Retire a workspace.

        Raises:
            TaskNotFoundError: The task does not exist.
            WorkspaceNotFoundError: The workspace does not belong to the task.
            WorkspaceError: The workspace was already removed.
            WorkspacePathError: The recorded path fails the managed-root check.
            WorkspaceDirtyError: It has uncommitted work and ``force`` is false.
            GitCommandError: Git refused to remove the worktree.
        """
        services = self._services
        spec = await services.repository.load_spec(task_id)

        async with services.workspace_locks.get(task_id):
            state = await services.project(task_id)
            workspace = self._require_live_workspace(state, task_id, workspace_id)

            # The whitelist runs before anything else touches the path.
            self._paths.ensure_managed(workspace.worktree_path)
            await self._reject_main_checkout(spec, workspace)

            pending = await self._count_pending_changes(workspace)
            if pending and not force:
                raise WorkspaceDirtyError(workspace_id, workspace.worktree_path, pending)

            await self._remove_worktree(spec, workspace, force=force)
            branch_deleted, kept_reason = await self._maybe_delete_branch(
                spec, state, workspace, delete_branch=delete_branch
            )

            await services.events.append(
                task_id,
                services.event_factory.workspace_removed(
                    task_id,
                    WorkspaceRemovedPayload(
                        workspace_id=workspace_id,
                        previous_path=workspace.worktree_path,
                        branch_name=workspace.branch_name,
                        branch_deleted=branch_deleted,
                        forced=force,
                        was_dirty=bool(pending),
                        pending_changes=pending,
                        reason=reason,
                    ),
                ),
            )

            refreshed = await services.refresh_state(task_id)
            updated = refreshed.workspace(workspace_id)
            if updated is not None:
                await services.workspaces.save(updated)

            logger.debug("Removed workspace %s from task %s", workspace_id, task_id)
            return RemovedWorkspace(
                workspace=updated or workspace,
                state=refreshed,
                branch_deleted=branch_deleted,
                branch_name=workspace.branch_name,
                forced=force,
                pending_changes=pending,
                branch_kept_reason=kept_reason,
            )

    # ------------------------------------------------------------------ #

    def _require_live_workspace(
        self, state: TaskState, task_id: str, workspace_id: str
    ) -> Workspace:
        workspace = state.workspace(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(
                workspace_id, task_id, tuple(item.id for item in state.workspaces)
            )
        if workspace.is_removed:
            raise WorkspaceError(
                f"Workspace {workspace_id} was already removed. Its history and checkpoints "
                f"are kept; run 'flowmarshal workspace list {task_id}' to see the current ones."
            )
        return workspace

    async def _reject_main_checkout(self, spec: TaskSpec, workspace: Workspace) -> None:
        """The user's own checkout is never a removal target."""
        if same_path(workspace.worktree_path, spec.repository.root):
            raise WorkspaceError(
                f"Workspace {workspace.id} points at the main checkout "
                f"({spec.repository.root}). FlowMarshal never modifies it."
            )

        main = await self._services.git.main_worktree(spec.repository.root)
        if main is not None and same_path(workspace.worktree_path, main.path):
            raise WorkspaceError(
                f"Workspace {workspace.id} points at the repository's main worktree "
                f"({main.path}). FlowMarshal never removes it."
            )

    async def _count_pending_changes(self, workspace: Workspace) -> int:
        """How much uncommitted work removal would discard."""
        if not workspace.worktree_path.is_dir():
            return 0
        try:
            return len(await self._services.git.status_changes(workspace.worktree_path))
        except FlowMarshalError:
            # A worktree git cannot inspect is reported by the removal itself.
            logger.warning(
                "Could not inspect %s before removal", workspace.worktree_path, exc_info=True
            )
            return 0

    async def _remove_worktree(self, spec: TaskSpec, workspace: Workspace, *, force: bool) -> None:
        root = spec.repository.root
        registered = await self._services.git.worktree_at(root, workspace.worktree_path)

        if registered is None:
            # Git no longer knows it: the directory was moved or deleted by
            # hand. Prune the stale administrative entry rather than pretend.
            logger.info("Git does not register %s; pruning stale metadata", workspace.worktree_path)
            await self._services.git.prune_worktrees(root)
            return

        await self._services.git.remove_worktree(root, workspace.worktree_path, force=force)

    async def _maybe_delete_branch(
        self,
        spec: TaskSpec,
        state: TaskState,
        workspace: Workspace,
        *,
        delete_branch: bool,
    ) -> tuple[bool, str | None]:
        """Delete the workspace branch, but only when every guard agrees."""
        if not delete_branch:
            return False, None

        branch = workspace.branch_name
        root = spec.repository.root

        ensure_branch_is_deletable(
            branch,
            policy=self._branches,
            base_branch=spec.repository.base_branch,
            checked_out_at=await self._services.git.branch_worktree(root, branch),
            other_users=tuple(
                other.id
                for other in state.live_workspaces
                if other.id != workspace.id and other.branch_name == branch
            ),
        )

        try:
            await self._services.git.delete_branch(root, branch)
        except GitCommandError as exc:
            # Almost always "not fully merged". Keeping the branch is the safe
            # outcome and the workspace is already gone, so this is reported,
            # not raised: the removal itself succeeded.
            logger.warning("Keeping branch %s: %s", branch, exc)
            return False, str(exc)

        return True, None
