"""Checking, after the fact, that an agent stayed inside its declared scope.

Runs after every execution. Reads ``git status`` in the worktree, compares each
changed path against the assignment's path claims, and notices commits the agent
made that FlowMarshal did not.

Nothing here writes, reverts or deletes. The report is input to a human
decision - it blocks ``accept-assignment`` until someone confirms, and that is
the whole of its authority.
"""

from __future__ import annotations

import logging
from pathlib import Path

from flowmarshal.domain.assignments import Assignment
from flowmarshal.domain.git import GitClient
from flowmarshal.domain.scope import ScopeFinding, ScopeReport, classify_change
from flowmarshal.errors import FlowMarshalError

__all__ = ["ScopeChecker"]

logger = logging.getLogger(__name__)

#: A run that touched more than this has a problem no report will fix; the
#: findings are capped so the output stays readable.
MAX_REPORTED_PATHS = 500


class ScopeChecker:
    """Compares what changed in a worktree against what was claimed."""

    __slots__ = ("_git",)

    def __init__(self, git: GitClient) -> None:
        self._git = git

    async def check(
        self,
        assignment: Assignment,
        workspace_path: Path,
        *,
        execution_id: str | None = None,
        base_commit: str | None = None,
    ) -> ScopeReport:
        """Build the scope report for one execution.

        Never raises for a repository it cannot read: a missing report must not
        turn a finished execution into a failed one. It comes back empty, and
        the caller says the check could not be made.
        """
        paths = await self._changed_paths(workspace_path)
        findings: list[ScopeFinding] = [
            classify_change(path, list(assignment.path_claims))
            for path in paths[:MAX_REPORTED_PATHS]
        ]

        return ScopeReport(
            assignment_id=assignment.assignment_id,
            execution_id=execution_id,
            findings=findings,
            unexpected_commits=list(await self._commits(workspace_path, base_commit)),
            checked_paths=len(paths),
        )

    async def _changed_paths(self, workspace_path: Path) -> tuple[str, ...]:
        try:
            changes = await self._git.status_changes(workspace_path)
        except FlowMarshalError:
            logger.warning("Could not read git status in %s", workspace_path, exc_info=True)
            return ()

        seen: dict[str, None] = {}
        for change in changes:
            seen.setdefault(change.path, None)
            if change.original_path:
                # A rename touches both ends, and the source may be somebody
                # else's file even when the destination is ours.
                seen.setdefault(change.original_path, None)
        return tuple(seen)

    async def _commits(self, workspace_path: Path, base_commit: str | None) -> tuple[str, ...]:
        if not base_commit:
            return ()
        try:
            return await self._git.commits_since(workspace_path, base_commit)
        except FlowMarshalError:
            logger.warning("Could not list commits in %s", workspace_path, exc_info=True)
            return ()
