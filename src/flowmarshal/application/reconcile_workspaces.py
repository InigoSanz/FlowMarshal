"""Use case: compare what FlowMarshal believes with what Git shows.

Three sources can disagree:

1. the **projection** built from the event log - what FlowMarshal intended;
2. the **metadata documents** under ``workspaces/`` - an auxiliary copy;
3. ``git worktree list`` - what actually exists.

Git wins on existence. The event log wins on intent. Reconciliation reports the
gaps; it does not paper over them, and ``--repair`` is deliberately unable to
do anything destructive.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from flowmarshal.application.dependencies import TaskServices
from flowmarshal.domain.git import GitWorktree
from flowmarshal.domain.tasks import TaskState
from flowmarshal.domain.workspaces import Workspace, WorkspaceStatus
from flowmarshal.storage.workspace_paths import WorkspacePathPolicy, same_path

__all__ = ["Divergence", "DivergenceKind", "ReconcileReport", "ReconcileWorkspacesService"]

logger = logging.getLogger(__name__)


class DivergenceKind(StrEnum):
    """What kind of disagreement was found."""

    MISSING_WORKTREE = "MISSING_WORKTREE"
    """Recorded in the log, absent from Git."""

    ORPHANED_WORKTREE = "ORPHANED_WORKTREE"
    """Present in Git under the managed root, unknown to the log."""

    BRANCH_MISMATCH = "BRANCH_MISMATCH"
    PATH_MISMATCH = "PATH_MISMATCH"
    UNEXPECTED_HEAD = "UNEXPECTED_HEAD"
    STALE_METADATA = "STALE_METADATA"
    """The ``workspaces/*.yaml`` copy disagrees with the projection."""

    PRUNABLE_WORKTREE = "PRUNABLE_WORKTREE"
    """Git itself marks the entry as removable."""

    DIRECTORY_NOT_A_WORKTREE = "DIRECTORY_NOT_A_WORKTREE"
    """A directory exists where a worktree should be, but Git disowns it."""


@dataclass(frozen=True, slots=True)
class Divergence:
    """One disagreement, with what can safely be done about it."""

    kind: DivergenceKind
    workspace_id: str | None
    detail: str
    path: Path | None = None
    repairable: bool = False
    """True when ``--repair`` can resolve it without destroying anything."""

    @property
    def severity(self) -> str:
        """Short label for display."""
        return "repairable" if self.repairable else "manual"


@dataclass(frozen=True, slots=True)
class ReconcileReport:
    """Everything reconciliation found, and what it changed."""

    task_id: str
    divergences: tuple[Divergence, ...] = ()
    repaired: tuple[str, ...] = ()
    checked_workspaces: int = 0
    git_worktrees: int = 0
    state: TaskState | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def is_consistent(self) -> bool:
        """True when the three sources agree."""
        return not self.divergences

    @property
    def repairable(self) -> tuple[Divergence, ...]:
        """Divergences ``--repair`` can resolve."""
        return tuple(item for item in self.divergences if item.repairable)


class ReconcileWorkspacesService:
    """Detects divergence and, when asked, applies non-destructive repairs."""

    __slots__ = ("_paths", "_services")

    def __init__(self, services: TaskServices, *, paths: WorkspacePathPolicy) -> None:
        self._services = services
        self._paths = paths

    async def execute(self, task_id: str, *, repair: bool = False) -> ReconcileReport:
        """Compare the three sources.

        ``repair`` may only refresh stale copies and mark a workspace as
        ``MISSING`` or ``ORPHANED``. It never deletes a directory, removes a
        branch, discards changes, or guesses which of two ambiguous workspaces
        is the real one - those need a human.

        Raises:
            TaskNotFoundError: The task does not exist.
        """
        services = self._services
        spec = await services.repository.load_spec(task_id)
        state = await services.project(task_id)

        worktrees = await services.git.list_worktrees(spec.repository.root)
        main = worktrees[0] if worktrees else None
        others = tuple(item for item in worktrees if main is None or item.path != main.path)

        divergences: list[Divergence] = []
        matched: set[str] = set()

        for workspace in state.live_workspaces:
            divergences.extend(self._inspect_workspace(workspace, others, matched))

        divergences.extend(self._find_orphans(state, others, matched))
        divergences.extend(await self._compare_metadata(task_id, state))

        repaired: list[str] = []
        notes: list[str] = []
        if repair:
            repaired, notes = await self._repair(spec.repository.root, state, divergences)

        report = ReconcileReport(
            task_id=task_id,
            divergences=tuple(divergences),
            repaired=tuple(repaired),
            checked_workspaces=len(state.live_workspaces),
            git_worktrees=len(others),
            state=state,
            notes=notes,
        )
        logger.debug("Reconciled %s: %s divergence(s)", task_id, len(report.divergences))
        return report

    # ------------------------------------------------------------------ #

    def _inspect_workspace(
        self,
        workspace: Workspace,
        worktrees: tuple[GitWorktree, ...],
        matched: set[str],
    ) -> list[Divergence]:
        found = next(
            (item for item in worktrees if same_path(item.path, workspace.worktree_path)), None
        )

        if found is None:
            by_branch = next(
                (item for item in worktrees if item.branch == workspace.branch_name), None
            )
            if by_branch is not None:
                matched.add(str(by_branch.path))
                return [
                    Divergence(
                        kind=DivergenceKind.PATH_MISMATCH,
                        workspace_id=workspace.id,
                        path=by_branch.path,
                        detail=(
                            f"branch {workspace.branch_name} is checked out at {by_branch.path}, "
                            f"but the workspace records {workspace.worktree_path}. The worktree "
                            f"was probably moved with 'git worktree move'."
                        ),
                    )
                ]

            kind = (
                DivergenceKind.DIRECTORY_NOT_A_WORKTREE
                if workspace.worktree_path.is_dir()
                else DivergenceKind.MISSING_WORKTREE
            )
            detail = (
                f"the directory {workspace.worktree_path} exists but git does not recognise it "
                f"as a worktree"
                if kind is DivergenceKind.DIRECTORY_NOT_A_WORKTREE
                else f"git has no worktree at {workspace.worktree_path}"
            )
            return [
                Divergence(
                    kind=kind,
                    workspace_id=workspace.id,
                    path=workspace.worktree_path,
                    detail=detail,
                    # Recording that it is gone is safe; deleting anything is not.
                    repairable=kind is DivergenceKind.MISSING_WORKTREE,
                )
            ]

        matched.add(str(found.path))
        divergences: list[Divergence] = []

        if found.branch != workspace.branch_name:
            divergences.append(
                Divergence(
                    kind=DivergenceKind.BRANCH_MISMATCH,
                    workspace_id=workspace.id,
                    path=found.path,
                    detail=(
                        f"git reports branch {found.branch or '(detached)'}, the workspace "
                        f"records {workspace.branch_name}"
                    ),
                )
            )
        if found.is_prunable:
            divergences.append(
                Divergence(
                    kind=DivergenceKind.PRUNABLE_WORKTREE,
                    workspace_id=workspace.id,
                    path=found.path,
                    detail=(
                        f"git marks the worktree at {found.path} as prunable: its directory is "
                        f"gone and only stale administrative metadata is left"
                    ),
                    # Pruning removes git's own bookkeeping for a directory that
                    # no longer exists. No user data can be lost by it.
                    repairable=True,
                )
            )
        return divergences

    def _find_orphans(
        self,
        state: TaskState,
        worktrees: tuple[GitWorktree, ...],
        matched: set[str],
    ) -> list[Divergence]:
        """Worktrees under the managed root that no live workspace claims.

        Only the managed root is considered: a worktree the user created
        elsewhere is none of FlowMarshal's business.
        """
        orphans: list[Divergence] = []

        for worktree in worktrees:
            if str(worktree.path) in matched:
                continue
            if not self._paths.is_managed(worktree.path):
                continue

            removed = any(
                same_path(item.worktree_path, worktree.path)
                for item in state.workspaces
                if item.is_removed
            )
            detail = (
                f"git has a worktree at {worktree.path} on branch "
                f"{worktree.branch or '(detached)'} that "
                + (
                    "belongs to a workspace already recorded as removed"
                    if removed
                    else "no workspace claims"
                )
            )
            orphans.append(
                Divergence(
                    kind=DivergenceKind.ORPHANED_WORKTREE,
                    workspace_id=None,
                    path=worktree.path,
                    detail=detail,
                )
            )

        return orphans

    async def _compare_metadata(self, task_id: str, state: TaskState) -> list[Divergence]:
        stored = {item.id: item for item in await self._services.workspaces.list(task_id)}
        divergences: list[Divergence] = []

        for workspace in state.workspaces:
            copy = stored.get(workspace.id)
            if copy is None:
                divergences.append(
                    Divergence(
                        kind=DivergenceKind.STALE_METADATA,
                        workspace_id=workspace.id,
                        detail="no workspaces/*.yaml document exists for it",
                        repairable=True,
                    )
                )
            elif copy != workspace:
                divergences.append(
                    Divergence(
                        kind=DivergenceKind.STALE_METADATA,
                        workspace_id=workspace.id,
                        detail="the workspaces/*.yaml document disagrees with the event log",
                        repairable=True,
                    )
                )
        return divergences

    async def _repair(
        self, repository_root: Path, state: TaskState, divergences: list[Divergence]
    ) -> tuple[list[str], list[str]]:
        """Apply only the repairs that cannot lose anything."""
        repaired: list[str] = []
        notes: list[str] = []
        pruned = False

        for divergence in divergences:
            if not divergence.repairable or divergence.workspace_id is None:
                continue
            workspace = state.workspace(divergence.workspace_id)
            if workspace is None:
                continue

            if divergence.kind is DivergenceKind.STALE_METADATA:
                await self._services.workspaces.save(workspace)
                repaired.append(
                    f"rewrote the metadata document for {workspace.id} from the event log"
                )
            elif divergence.kind is DivergenceKind.PRUNABLE_WORKTREE:
                if not pruned:
                    # Removes git's bookkeeping for directories that are already
                    # gone. It cannot touch a worktree that still exists.
                    count = await self._services.git.prune_worktrees(repository_root)
                    pruned = True
                    repaired.append(f"pruned {count} stale git worktree entr(y/ies)")
                await self._mark_missing(workspace, repaired, notes)
            elif divergence.kind is DivergenceKind.MISSING_WORKTREE:
                await self._mark_missing(workspace, repaired, notes)

        return repaired, self._add_manual_note(divergences, notes)

    async def _mark_missing(
        self, workspace: Workspace, repaired: list[str], notes: list[str]
    ) -> None:
        """Record that a workspace is gone, without touching anything else."""
        await self._services.workspaces.save(
            workspace.model_copy(update={"status": WorkspaceStatus.MISSING})
        )
        repaired.append(f"marked {workspace.id} as MISSING in its metadata document")
        notes.append(
            f"{workspace.id} is recorded as MISSING. Its branch {workspace.branch_name} still "
            f"exists; nothing was deleted. Remove the workspace explicitly if it is no longer "
            f"wanted."
        )

    @staticmethod
    def _add_manual_note(divergences: list[Divergence], notes: list[str]) -> list[str]:
        unrepairable = [item for item in divergences if not item.repairable]
        if unrepairable:
            notes.append(
                f"{len(unrepairable)} divergence(s) need a human decision. --repair never "
                f"deletes directories or branches, discards changes, or picks between two "
                f"candidate workspaces."
            )
        return notes
