"""Git contracts.

FlowMarshal drives the real ``git`` executable (see ADR-0002), so the domain only
describes *what* it needs to know, never how the porcelain is parsed.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "GitClient",
    "GitEvidence",
    "GitFileChange",
    "GitFileState",
    "GitRepositoryInfo",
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


class GitClient(ABC):
    """The Git surface FlowMarshal needs through phase 2.

    Branch creation, worktrees and integration land in phase 3; they are not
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
