"""Use case: create an isolated Git worktree for a line of work.

This is the one operation in FlowMarshal that changes Git *before* it changes
the event log, because a worktree cannot be recorded until it exists. That
ordering is what makes compensation necessary: see :meth:`PrepareWorkspaceService.execute`.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path

from flowmarshal.application.dependencies import TaskServices
from flowmarshal.domain.assignments import Assignment
from flowmarshal.domain.branch_policy import BranchNamePolicy
from flowmarshal.domain.events import WorkspacePreparedPayload
from flowmarshal.domain.tasks import TaskSpec, TaskState
from flowmarshal.domain.workspaces import Workspace, WorkspaceKind
from flowmarshal.errors import (
    AssignmentNotFoundError,
    AssignmentNotTransferableError,
    FlowMarshalError,
    GitCommandError,
    InvalidBranchNameError,
    WorkspaceAlreadyExistsError,
    WorkspaceCompensationError,
    WorkspaceError,
)
from flowmarshal.storage.workspace_paths import WorkspacePathPolicy, same_path

__all__ = ["PrepareWorkspaceService", "PreparedWorkspace"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PreparedWorkspace:
    """A created worktree and the state that followed it."""

    workspace: Workspace
    state: TaskState
    assignment: Assignment | None


class PrepareWorkspaceService:
    """Creates a branch and a worktree, verifies them, then records them."""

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
        *,
        assignment_id: str | None = None,
        kind: WorkspaceKind = WorkspaceKind.ASSIGNMENT,
    ) -> PreparedWorkspace:
        """Prepare a workspace for an assignment, or an integration workspace.

        Everything is checked before Git is touched. Once ``git worktree add``
        succeeds, a failure to append ``WORKSPACE_PREPARED`` leaves Git ahead of
        the log, so the worktree and the branch are rolled back. If that
        rollback also fails, :class:`WorkspaceCompensationError` reports the
        exact state and the commands to finish by hand - a partial success is
        never reported as a success.

        Raises:
            TaskNotFoundError: The task does not exist.
            AssignmentNotFoundError: The assignment does not belong to the task.
            WorkspaceAlreadyExistsError: The assignment already has a workspace.
            WorkspaceError: A precondition failed, e.g. the branch already exists.
            WorkspacePathTooLongError: The planned path is unusable on Windows.
            GitCommandError: Git refused to create the worktree.
            WorkspaceCompensationError: Git changed but could not be recorded
                or rolled back.
        """
        services = self._services
        spec = await services.repository.load_spec(task_id)

        # One preparation at a time per task: two concurrent calls would
        # otherwise be able to pick the same path or branch.
        async with services.workspace_locks.get(task_id):
            state = await services.project(task_id)
            assignment = self._resolve_assignment(state, task_id, assignment_id)

            # Checked before anything is generated so the refusal names the real
            # reason rather than the branch collision it would cause.
            if kind is WorkspaceKind.INTEGRATION and state.integration_workspace is not None:
                raise WorkspaceError(
                    f"Task {task_id} already has an integration workspace "
                    f"({state.integration_workspace.id}). Remove it before preparing another."
                )

            workspace_id = services.ids.new_workspace_id()
            branch = self._branch_for(task_id, workspace_id, kind)
            worktree_path = self._paths.workspace_dir(spec.repository.root, task_id, workspace_id)
            base_commit = await self._resolve_base_commit(spec)

            await self._check_preconditions(spec, branch=branch, path=worktree_path)
            return await self._create(
                spec=spec,
                assignment=assignment,
                workspace_id=workspace_id,
                branch=branch,
                worktree_path=worktree_path,
                base_commit=base_commit,
                kind=kind,
            )

    # ------------------------------------------------------------------ #

    def _branch_for(self, task_id: str, workspace_id: str, kind: WorkspaceKind) -> str:
        if kind is WorkspaceKind.INTEGRATION:
            return self._branches.for_integration(task_id)
        return self._branches.for_workspace(task_id, workspace_id)

    def _resolve_assignment(
        self, state: TaskState, task_id: str, assignment_id: str | None
    ) -> Assignment | None:
        if assignment_id is None:
            return None

        assignment = state.assignment(assignment_id)
        if assignment is None:
            raise AssignmentNotFoundError(
                assignment_id, task_id, tuple(item.assignment_id for item in state.assignments)
            )
        if assignment.is_terminal:
            raise AssignmentNotTransferableError(assignment_id, assignment.status.value)
        if assignment.workspace_id is not None:
            existing = state.workspace(assignment.workspace_id)
            if existing is not None and not existing.is_removed:
                raise WorkspaceAlreadyExistsError(assignment_id, assignment.workspace_id)
        return assignment

    async def _resolve_base_commit(self, spec: TaskSpec) -> str:
        """Use the commit the task was created from, not where the branch is now.

        A task started last week must still branch from where it began, even if
        the base branch has moved on since. That is what makes a worktree
        reproducible.
        """
        recorded = spec.repository.base_commit
        if recorded is None:
            raise WorkspaceError(
                f"Task {spec.id} was created in a repository with no commits, so there is no "
                f"base commit to branch from. Commit something in {spec.repository.root} and "
                f"create the task again."
            )

        resolved = await self._services.git.resolve_commit(spec.repository.root, recorded)
        if resolved is None:
            raise WorkspaceError(
                f"The base commit {recorded[:12]} recorded for task {spec.id} no longer exists "
                f"in {spec.repository.root}. It may have been garbage-collected after a reset "
                f"or a force-push. FlowMarshal will not silently branch from somewhere else."
            )
        return resolved

    async def _check_preconditions(self, spec: TaskSpec, *, branch: str, path: Path) -> None:
        services = self._services
        root = spec.repository.root

        # Off the event loop, like every other filesystem call in the codebase.
        if not await asyncio.to_thread(root.is_dir):
            raise WorkspaceError(
                f"The repository {root} recorded for task {spec.id} no longer exists."
            )

        self._paths.ensure_length_is_workable(path)
        # Belt and braces: the path is built by policy, but a misconfigured
        # workspace root must not let it land outside the managed area.
        if not self._paths.is_managed(path):
            raise WorkspaceError(
                f"The planned worktree path {path} is not inside the managed workspace root "
                f"({self._paths.root}). Check 'workspace.root' in your configuration."
            )

        if not await services.git.is_valid_branch_name(branch):
            raise InvalidBranchNameError(branch, "git rejected it with check-ref-format")
        if await services.git.branch_exists(root, branch):
            raise WorkspaceError(
                f"Branch {branch!r} already exists in {root}. FlowMarshal will not reuse an "
                f"existing branch for a new workspace; delete it, or reconcile the task."
            )
        if await asyncio.to_thread(path.exists):
            raise WorkspaceError(
                f"The worktree path {path} already exists. Run "
                f"'flowmarshal workspace reconcile {spec.id} --check' to see what owns it."
            )

        for worktree in await services.git.list_worktrees(root):
            if same_path(worktree.path, path):
                raise WorkspaceError(
                    f"Git already registers a worktree at {path}. Reconcile the task before "
                    f"preparing another workspace."
                )

    async def _create(
        self,
        *,
        spec: TaskSpec,
        assignment: Assignment | None,
        workspace_id: str,
        branch: str,
        worktree_path: Path,
        base_commit: str,
        kind: WorkspaceKind,
    ) -> PreparedWorkspace:
        services = self._services
        root = spec.repository.root

        await services.git.add_worktree(
            root, path=worktree_path, branch=branch, base_commit=base_commit
        )

        # From here on Git is ahead of the log, so every failure compensates.
        try:
            head = await self._verify(root, worktree_path, branch=branch, commit=base_commit)
            await services.events.append(
                spec.id,
                services.event_factory.workspace_prepared(
                    spec.id,
                    WorkspacePreparedPayload(
                        workspace_id=workspace_id,
                        kind=kind,
                        assignment_id=assignment.assignment_id if assignment else None,
                        repository_root=root,
                        worktree_path=worktree_path,
                        branch_name=branch,
                        base_commit=base_commit,
                        head_commit=head,
                        verified=True,
                    ),
                ),
            )
        except Exception as exc:
            await self._compensate(root, worktree_path=worktree_path, branch=branch, cause=exc)
            raise

        refreshed = await services.refresh_state(spec.id)
        workspace = refreshed.workspace(workspace_id)
        if workspace is None:  # pragma: no cover - the projector just created it
            msg = f"workspace {workspace_id} vanished from the projection"
            raise WorkspaceError(msg)

        await services.workspaces.save(workspace)
        logger.debug("Prepared workspace %s at %s on %s", workspace_id, worktree_path, branch)

        return PreparedWorkspace(
            workspace=workspace,
            state=refreshed,
            assignment=refreshed.assignment(assignment.assignment_id) if assignment else None,
        )

    async def _verify(self, root: Path, path: Path, *, branch: str, commit: str) -> str | None:
        """Ask Git to confirm what was just created.

        Git is the authority on whether a worktree exists; trusting the exit
        code of ``worktree add`` alone would record a workspace that might not
        match what is on disk.
        """
        worktree = await self._services.git.worktree_at(root, path)
        if worktree is None:
            msg = f"git does not report a worktree at {path} after creating it"
            raise WorkspaceError(msg)
        if worktree.branch != branch:
            msg = f"git reports branch {worktree.branch!r} at {path}, expected {branch!r}"
            raise WorkspaceError(msg)
        if worktree.head is not None and worktree.head != commit:
            msg = f"git reports HEAD {worktree.head[:12]} at {path}, expected {commit[:12]}"
            raise WorkspaceError(msg)
        return worktree.head

    async def _compensate(
        self, root: Path, *, worktree_path: Path, branch: str, cause: BaseException
    ) -> None:
        """Undo a worktree that could not be recorded.

        Only ever removes what this operation created. The branch is deleted
        because it was created by the same ``worktree add``; a branch that
        existed beforehand is never touched, since preparation refuses to start
        when the branch already exists.
        """
        logger.warning(
            "Rolling back worktree %s after %s", worktree_path, type(cause).__name__, exc_info=True
        )
        problems: list[str] = []

        try:
            await self._services.git.remove_worktree(root, worktree_path, force=True)
        except (GitCommandError, FlowMarshalError) as exc:
            problems.append(f"could not remove the worktree: {exc}")

        if not problems:
            try:
                await self._services.git.delete_branch(root, branch)
            except (GitCommandError, FlowMarshalError) as exc:
                problems.append(f"could not delete the branch: {exc}")

        if problems:
            raise WorkspaceCompensationError(
                repository_root=root,
                worktree_path=worktree_path,
                branch=branch,
                cause=str(cause),
                compensation_detail="; ".join(problems),
            ) from cause

        logger.info("Rolled back worktree %s and branch %s", worktree_path, branch)
