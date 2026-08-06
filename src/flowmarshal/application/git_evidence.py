"""Capturing what Git says about a workspace.

This is the half of a checkpoint an agent cannot argue with, so it is collected
directly from the ``git`` executable rather than from anything the agent
reports.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from flowmarshal.domain.git import GitClient, GitEvidence
from flowmarshal.errors import CheckpointError

__all__ = ["CapturedEvidence", "GitEvidenceCollector"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CapturedEvidence:
    """Structured evidence plus the two patches it refers to."""

    evidence: GitEvidence
    working_patch: bytes
    staged_patch: bytes


class GitEvidenceCollector:
    """Builds :class:`GitEvidence` for a repository."""

    __slots__ = ("_git",)

    def __init__(self, git: GitClient) -> None:
        self._git = git

    async def collect(self, root: Path) -> CapturedEvidence:
        """Capture branch, HEAD, status and both diffs.

        Raises:
            CheckpointError: git failed. No checkpoint is written and no event
                is recorded, so a partial capture never becomes history.
        """
        head = await self._git.head_commit(root)
        branch = await self._git.current_branch(root)
        has_commits = head is not None

        changes = await self._git.status_changes(root)
        working_patch = await self._git.diff(root, staged=False)
        staged_patch = await self._staged_patch(root, has_commits=has_commits)

        evidence = GitEvidence(
            repository_root=root,
            branch=branch,
            head_commit=head,
            # A repository without commits has no branch to be detached from.
            is_detached=has_commits and branch is None,
            has_commits=has_commits,
            changes=list(changes),
            working_patch_bytes=len(working_patch),
            staged_patch_bytes=len(staged_patch),
        )
        return CapturedEvidence(
            evidence=evidence,
            working_patch=working_patch,
            staged_patch=staged_patch,
        )

    async def _staged_patch(self, root: Path, *, has_commits: bool) -> bytes:
        try:
            return await self._git.diff(root, staged=True)
        except CheckpointError:
            if has_commits:
                raise
            # Some git versions cannot diff the index against a HEAD that does
            # not exist yet. That is not a broken repository, so the checkpoint
            # proceeds with an empty staged patch and says so in the log.
            logger.warning(
                "Could not capture the staged diff of %s: the repository has no commits yet; "
                "recording an empty staged patch",
                root,
                exc_info=True,
            )
            return b""
