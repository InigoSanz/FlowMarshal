"""Executable resolution.

On Windows the same logical tool can be ``git.exe``, ``npm.cmd`` or
``mvnw.cmd``. :func:`shutil.which` already applies ``PATHEXT`` and accepts an
explicit path, so we delegate to it rather than reimplementing the lookup, and
we always hand an *absolute* path to the process runner. That removes any
ambiguity about which copy of a tool got executed.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

__all__ = ["ResolvedExecutable", "resolve_executable"]

#: Extensions that Windows launches through the command interpreter rather than
#: directly. CPython's ``subprocess`` quotes their arguments with ``cmd.exe``
#: rules (CVE-2024-1874 fix), which is why FlowMarshal requires Python >= 3.13 and
#: never needs ``shell=True``.
BATCH_SUFFIXES: frozenset[str] = frozenset({".cmd", ".bat"})


@dataclass(frozen=True, slots=True)
class ResolvedExecutable:
    """An executable name resolved to a concrete file on disk."""

    requested: str
    """What the caller asked for, e.g. ``"npm"``."""

    path: Path
    """Absolute path to the resolved file, e.g. ``C:\\...\\npm.cmd``."""

    @property
    def is_batch_script(self) -> bool:
        """True for ``.cmd``/``.bat``, which Windows runs via the interpreter."""
        return self.path.suffix.lower() in BATCH_SUFFIXES


def resolve_executable(name: str, *, search_path: str | None = None) -> ResolvedExecutable | None:
    """Resolve ``name`` to an executable file, or return ``None``.

    Args:
        name: A bare command (``"git"``), a relative path, or an absolute path.
            Paths containing spaces are supported and need no quoting: the
            result is passed to the runner as a single argv entry.
        search_path: Overrides ``PATH`` for the lookup. Mainly for tests.

    Returns:
        The resolved executable, or ``None`` when nothing matched. A missing
        tool is an expected outcome here, not an error.
    """
    candidate = name.strip()
    if not candidate:
        return None

    found = shutil.which(candidate, path=search_path)
    if found is None:
        return None

    return ResolvedExecutable(requested=name, path=Path(found).absolute())
