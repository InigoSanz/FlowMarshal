"""Git contracts.

FlowMarshal drives the real ``git`` executable (see ADR-0002), so the domain only
describes *what* it needs to know, never how the porcelain is parsed.
"""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "GitBranch",
    "GitClient",
    "GitEvidence",
    "GitFileChange",
    "GitFileState",
    "GitRepositoryInfo",
    "GitWorktree",
    "GitWorktreeRemovalResult",
]


@dataclass(frozen=True, slots=True)
class GitRepositoryInfo:
    """Snapshot of the repository containing a given directory."""

    root: Path
    branch: str | None
    """``None`` when HEAD is detached or the repository has no commit yet."""

    head: str | None
    """Abbreviated commit hash, ``None`` on an unborn branch."""

    origin_url: str | None
    """URL of the ``origin`` remote, ``None`` when not configured."""

    pending_changes: int
    """Number of entries reported by ``git status --porcelain``."""

    @property
    def is_dirty(self) -> bool:
        """True when the working tree or index has uncommitted entries."""
        return self.pending_changes > 0

    @property
    def name(self) -> str:
        """Repository directory name, used for display."""
        return self.root.name


class GitFileState(StrEnum):
    """Where a change lives relative to the index."""

    STAGED = "STAGED"
    """Differs between HEAD and the index."""

    MODIFIED = "MODIFIED"
    """Differs between the index and the working tree."""

    UNTRACKED = "UNTRACKED"
    IGNORED = "IGNORED"


class GitFileChange(BaseModel):
    """One entry of ``git status --porcelain=v1 -z``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    """Repository-relative and forward-slashed, exactly as git reports it.

    With ``-z`` git emits raw UTF-8 bytes and does no quoting, so paths with
    spaces or non-ASCII characters survive intact.
    """

    index_status: str = Field(max_length=1)
    worktree_status: str = Field(max_length=1)

    original_path: str | None = None
    """Source path of a rename or copy."""

    @property
    def states(self) -> tuple[GitFileState, ...]:
        """Which buckets this entry belongs to."""
        if self.index_status == "?" and self.worktree_status == "?":
            return (GitFileState.UNTRACKED,)
        if self.index_status == "!" and self.worktree_status == "!":
            return (GitFileState.IGNORED,)
        found: list[GitFileState] = []
        if self.index_status not in {" ", "?", "!"}:
            found.append(GitFileState.STAGED)
        if self.worktree_status not in {" ", "?", "!"}:
            found.append(GitFileState.MODIFIED)
        return tuple(found)


class GitEvidence(BaseModel):
    """The repository exactly as it stood when a checkpoint was taken.

    This is the half of a checkpoint that an agent cannot talk its way around.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository_root: Path
    branch: str | None = None
    """``None`` on a detached HEAD."""

    head_commit: str | None = None
    """Full sha, ``None`` in a repository without commits."""

    is_detached: bool = False
    has_commits: bool = True

    changes: list[GitFileChange] = Field(default_factory=list)

    working_patch_bytes: int = 0
    """Size of the unstaged diff. Zero means no patch file was written."""

    staged_patch_bytes: int = 0

    @property
    def staged_files(self) -> tuple[str, ...]:
        """Paths with changes in the index."""
        return tuple(c.path for c in self.changes if GitFileState.STAGED in c.states)

    @property
    def modified_files(self) -> tuple[str, ...]:
        """Paths modified in the working tree but not staged."""
        return tuple(c.path for c in self.changes if GitFileState.MODIFIED in c.states)

    @property
    def untracked_files(self) -> tuple[str, ...]:
        """Paths git does not track.

        Only the paths: their contents are not captured. See
        :class:`~flowmarshal.domain.checkpoints.CheckpointManifest`.
        """
        return tuple(c.path for c in self.changes if GitFileState.UNTRACKED in c.states)

    @property
    def is_dirty(self) -> bool:
        """True when the working tree or index has any entry."""
        return bool(self.changes)


@dataclass(frozen=True, slots=True)
class GitWorktree:
    """One entry of ``git worktree list --porcelain``.

    This is what Git says exists, which is the only authority on the matter:
    a workspace recorded in the event log but absent here is missing, and a
    worktree here with no recorded workspace is orphaned.
    """

    path: Path
    head: str | None = None
    """Full sha checked out, ``None`` for a bare or unborn worktree."""

    branch: str | None = None
    """Short branch name, ``None`` when HEAD is detached or the worktree is bare."""

    is_bare: bool = False
    is_detached: bool = False
    is_locked: bool = False
    is_prunable: bool = False

    @property
    def name(self) -> str:
        """Directory name of the worktree."""
        return self.path.name


@dataclass(frozen=True, slots=True)
class GitBranch:
    """A branch and, when it is checked out somewhere, where."""

    name: str
    commit: str | None = None
    worktree_path: Path | None = None
    """Worktree that has it checked out. A branch in use cannot be deleted."""

    @property
    def is_checked_out(self) -> bool:
        """True when some worktree currently has this branch."""
        return self.worktree_path is not None


@dataclass(frozen=True, slots=True)
class GitWorktreeRemovalResult:
    """Outcome of retiring a worktree."""

    path: Path
    removed: bool
    forced: bool = False
    detail: str = ""


class GitClient(ABC):
    """The Git surface FlowMarshal needs through phase 3.

    Merging, conflict resolution and push land in phase 7; they are not
    declared here to keep the contract honest.
    """

    __slots__ = ()

    @abstractmethod
    async def version(self) -> str | None:
        """Return the ``git --version`` output, or ``None`` when git is absent."""

    @abstractmethod
    async def repository_root(self, cwd: Path) -> Path | None:
        """Return the working-tree root containing ``cwd``, or ``None``."""

    @abstractmethod
    async def describe(self, cwd: Path) -> GitRepositoryInfo | None:
        """Return a repository snapshot, or ``None`` when ``cwd`` is not in a repo."""

    @abstractmethod
    async def head_commit(self, cwd: Path) -> str | None:
        """Full HEAD sha, or ``None`` when the repository has no commit yet."""

    @abstractmethod
    async def current_branch(self, cwd: Path) -> str | None:
        """Checked-out branch, or ``None`` when HEAD is detached."""

    @abstractmethod
    async def status_changes(self, cwd: Path) -> tuple[GitFileChange, ...]:
        """Parse ``git status --porcelain=v1 -z`` into structured entries.

        Raises:
            CheckpointError: git failed or produced output that cannot be parsed.
        """

    @abstractmethod
    async def diff(self, cwd: Path, *, staged: bool) -> bytes:
        """Return a patch as raw bytes.

        ``staged=False`` diffs the working tree against the index;
        ``staged=True`` diffs the index against HEAD. Bytes rather than text so
        the patch stays byte-identical and remains applicable.

        Raises:
            CheckpointError: git failed.
        """

    @abstractmethod
    async def list_tracked_files(self, cwd: Path) -> tuple[str, ...]:
        """Repository-relative paths of every tracked file.

        Read from ``git ls-files -z`` rather than by walking the disk: git
        already knows, it excludes ignored files and ``.git`` for free, and it
        will not follow a symlink out of the repository.

        Raises:
            GitCommandError: git failed.
        """

    # -- refs -------------------------------------------------------------- #

    @abstractmethod
    async def commits_since(self, cwd: Path, base_commit: str) -> tuple[str, ...]:
        """Commit subjects between ``base_commit`` and HEAD, newest first.

        Used to notice that an agent committed. FlowMarshal owns the branch
        lifecycle, so a commit it did not make is reported for review - never
        rewritten or removed, because the work in it is real.
        """

    @abstractmethod
    async def is_valid_branch_name(self, name: str) -> bool:
        """Ask git itself whether ``name`` is an acceptable branch ref.

        Git is the authority. :class:`~flowmarshal.domain.branch_policy.BranchNamePolicy`
        adds a stricter local policy on top, but never overrides this answer.
        """

    @abstractmethod
    async def resolve_commit(self, cwd: Path, revision: str) -> str | None:
        """Resolve ``revision`` to a full commit sha, or ``None`` if unknown."""

    @abstractmethod
    async def branch_exists(self, cwd: Path, branch: str) -> bool:
        """True when a local branch of that name exists."""

    @abstractmethod
    async def delete_branch(self, cwd: Path, branch: str) -> None:
        """Delete a local branch with ``git branch --delete``.

        The safe form: git refuses to drop a branch whose commits are not
        merged anywhere. FlowMarshal never passes ``--force``.

        Raises:
            GitCommandError: git refused, e.g. unmerged or checked out.
        """

    # -- worktrees --------------------------------------------------------- #

    @abstractmethod
    async def add_worktree(self, cwd: Path, *, path: Path, branch: str, base_commit: str) -> None:
        """Create a worktree at ``path`` on a new ``branch`` starting at ``base_commit``.

        Raises:
            GitCommandError: git refused to create it.
        """

    @abstractmethod
    async def list_worktrees(self, cwd: Path) -> tuple[GitWorktree, ...]:
        """Every worktree of the repository, main checkout included.

        Parsed from ``--porcelain``, never from the human-readable listing.

        Raises:
            GitCommandError: git failed or its output could not be parsed.
        """

    @abstractmethod
    async def remove_worktree(
        self, cwd: Path, path: Path, *, force: bool = False
    ) -> GitWorktreeRemovalResult:
        """Retire a worktree with ``git worktree remove``.

        Delegating to git rather than deleting the directory is deliberate: git
        validates that the path really is one of its worktrees and cleans up its
        own administrative files.

        Raises:
            GitCommandError: git refused, e.g. the worktree is dirty.
        """

    @abstractmethod
    async def prune_worktrees(self, cwd: Path) -> int:
        """Drop administrative entries whose directory is gone.

        Returns:
            How many entries git reported pruning.
        """

    # -- derived helpers --------------------------------------------------- #

    async def main_worktree(self, cwd: Path) -> GitWorktree | None:
        """The main checkout, which FlowMarshal never modifies."""
        worktrees = await self.list_worktrees(cwd)
        return worktrees[0] if worktrees else None

    async def worktree_at(self, cwd: Path, path: Path) -> GitWorktree | None:
        """The worktree registered at ``path``, if git knows one."""
        target = _normalise(path)
        for worktree in await self.list_worktrees(cwd):
            if _normalise(worktree.path) == target:
                return worktree
        return None

    async def branch_worktree(self, cwd: Path, branch: str) -> Path | None:
        """Path of the worktree that has ``branch`` checked out, if any."""
        for worktree in await self.list_worktrees(cwd):
            if worktree.branch == branch:
                return worktree.path
        return None

    async def is_clean(self, cwd: Path) -> bool:
        """True when the working tree and index of ``cwd`` have no entries."""
        return not await self.status_changes(cwd)


def _normalise(path: Path) -> str:
    """Compare paths the way the host filesystem does.

    Windows is case-insensitive, so ``C:\\Users`` and ``c:\\users`` are the same
    directory and must compare equal when deciding whether a path is inside the
    managed root.
    """
    return os.path.normcase(os.path.normpath(str(path)))
