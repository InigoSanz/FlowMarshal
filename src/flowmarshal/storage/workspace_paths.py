"""Where worktrees live, and which paths FlowMarshal is allowed to touch.

Two separate jobs, deliberately in one place:

* **building** a path that is short enough to survive Windows;
* **validating** that a path handed to a destructive operation is inside the
  managed root and is what it claims to be.

The second is the more important one. See :doc:`../../docs/worktree-safety`.
"""

from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from flowmarshal.errors import WorkspacePathError, WorkspacePathTooLongError

__all__ = [
    "WORKTREE_DIRNAME",
    "WorkspacePathPolicy",
    "is_reparse_point",
    "repository_fingerprint",
    "same_path",
]

#: A single letter, not "worktrees". Every character here is one fewer available
#: to the project's own files, and Windows caps most paths at 260.
WORKTREE_DIRNAME = "w"

#: 12 hex characters of SHA-256: collision-free in practice for the number of
#: repositories one developer has, and short.
FINGERPRINT_LENGTH = 12

#: Beyond this, the remaining budget under MAX_PATH is too small for a real
#: project tree (node_modules, target/, deep Java packages).
DEFAULT_PATH_WARNING_THRESHOLD = 200


def repository_fingerprint(repository_root: Path) -> str:
    """Stable short identifier for a repository, derived from its canonical path.

    Hashed rather than embedded so the directory name neither leaks the full
    path nor inherits its length. Case-folded first because ``C:\\Repos\\app``
    and ``c:\\repos\\app`` are the same repository on Windows and must produce
    the same fingerprint.
    """
    canonical = os.path.normcase(os.path.normpath(str(_safe_resolve(repository_root))))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return digest[:FINGERPRINT_LENGTH]


def same_path(left: Path, right: Path) -> bool:
    """Compare two paths the way the host filesystem does."""
    return _normalise(left) == _normalise(right)


def is_reparse_point(path: Path) -> bool:
    """True when ``path`` is a symlink, junction or other reparse point.

    ``Path.is_symlink()`` alone is not enough on Windows: a directory junction
    is a reparse point that it does not report, and a junction is exactly how a
    path inside the managed root can point somewhere else entirely.
    """
    try:
        info = path.lstat()
    except OSError:
        return False

    attributes = getattr(info, "st_file_attributes", None)
    if attributes is not None:
        return bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    return path.is_symlink()


def _normalise(path: Path) -> str:
    return os.path.normcase(os.path.normpath(str(_safe_resolve(path))))


def _safe_resolve(path: Path) -> Path:
    """Resolve without requiring the path to exist."""
    try:
        return path.resolve()
    except OSError:  # pragma: no cover - only on a malformed device path
        return path.absolute()


@dataclass(frozen=True, slots=True)
class WorkspacePathPolicy:
    """Builds worktree paths and guards the managed root.

    Layout::

        <root>\\<repository-fingerprint>\\<task-short>\\<workspace-short>

    For example::

        %LOCALAPPDATA%\\FlowMarshal\\w\\3f9a1c2b7d04\\20260806-ab12cd34\\ef56gh78
    """

    root: Path
    warning_threshold: int = DEFAULT_PATH_WARNING_THRESHOLD

    def repository_dir(self, repository_root: Path) -> Path:
        """Directory holding every workspace of one repository."""
        return self.root / repository_fingerprint(repository_root)

    def task_dir(self, repository_root: Path, task_id: str) -> Path:
        """Directory holding every workspace of one task."""
        return self.repository_dir(repository_root) / _task_segment(task_id)

    def workspace_dir(self, repository_root: Path, task_id: str, workspace_id: str) -> Path:
        """Where one workspace's worktree goes."""
        return self.task_dir(repository_root, task_id) / _workspace_segment(workspace_id)

    def ensure_length_is_workable(self, path: Path) -> None:
        """Refuse a path that leaves too little room for the project's files.

        Raises:
            WorkspacePathTooLongError: The path exceeds the threshold.
        """
        length = len(str(path))
        if length > self.warning_threshold:
            raise WorkspacePathTooLongError(path, length, self.warning_threshold)

    def is_managed(self, path: Path) -> bool:
        """True when ``path`` is strictly inside the managed root."""
        try:
            self.ensure_managed(path)
        except WorkspacePathError:
            return False
        return True

    def ensure_managed(self, path: Path) -> Path:
        """Validate that ``path`` may be operated on, and return it canonicalised.

        This is the whitelist every destructive operation passes through.
        FlowMarshal never runs a recursive delete on a path it was handed; it
        delegates to ``git worktree remove``. This check is the layer in front
        of that, so a malformed or crafted path is rejected before git sees it.

        Raises:
            WorkspacePathError: The path is empty, is the managed root itself,
                escapes the root, or traverses a reparse point.
        """
        if not str(path).strip():
            raise WorkspacePathError(path, "the path is empty")

        resolved = _safe_resolve(path)
        root = _safe_resolve(self.root)

        if _normalise(resolved) == _normalise(root):
            raise WorkspacePathError(path, "it is the managed workspace root itself")

        # resolve() has already followed any link, so a path that escaped the
        # root fails here regardless of how it was written.
        if not _is_inside(resolved, root):
            raise WorkspacePathError(
                path, f"it is outside the managed workspace root ({self.root})"
            )

        for ancestor in _chain_to(resolved, root):
            if is_reparse_point(ancestor):
                raise WorkspacePathError(
                    path,
                    f"{ancestor} is a symlink, junction or reparse point, which could "
                    f"redirect the operation outside the managed root",
                )

        return resolved


def _is_inside(candidate: Path, root: Path) -> bool:
    """True when ``candidate`` is a strict descendant of ``root``."""
    normalised_root = _normalise(root)
    normalised = _normalise(candidate)
    if normalised == normalised_root:
        return False
    return normalised.startswith(normalised_root + os.sep)


def _chain_to(path: Path, root: Path) -> tuple[Path, ...]:
    """Every component from ``path`` up to but excluding ``root``."""
    chain: list[Path] = []
    current = path
    normalised_root = _normalise(root)
    while _normalise(current) != normalised_root:
        chain.append(current)
        parent = current.parent
        if parent == current:  # pragma: no cover - reached the drive root
            break
        current = parent
    return tuple(chain)


def _task_segment(task_id: str) -> str:
    """``FM-20260806-AB12CD34`` becomes ``20260806-ab12cd34``.

    The ``FM-`` prefix is constant, so spending three characters of the path
    budget on it buys nothing.
    """
    return task_id.removeprefix("FM-").lower()


def _workspace_segment(workspace_id: str) -> str:
    """``WS-EF56GH78`` becomes ``ef56gh78``."""
    return workspace_id.removeprefix("WS-").lower()
