"""Git contracts.

FlowMarshal drives the real ``git`` executable (see ADR-0002), so the domain only
describes *what* it needs to know, never how the porcelain is parsed.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

__all__ = ["GitClient", "GitRepositoryInfo"]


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


class GitClient(ABC):
    """Read-only Git surface needed by phase 1.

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
