"""Path scopes a planned assignment claims, and how they are compared.

The comparison is deliberately **conservative**. A general glob-intersection
solver is subtle enough to be wrong in ways nobody notices, and a wrong answer
here means either blocking a valid plan or waving through two agents that will
fight over the same files.

So there are three outcomes, not two: patterns certainly overlap, certainly do
not, or the analyser cannot tell. The third is reported as a warning that names
the scopes involved, never silently treated as "independent".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

__all__ = [
    "MAX_PATTERN_LENGTH",
    "OverlapKind",
    "PathClaim",
    "PathClaimMode",
    "PathScope",
    "classify_overlap",
    "normalise_pattern",
]

#: Long enough for a deep monorepo path, short enough that nothing pathological
#: reaches the matcher.
MAX_PATTERN_LENGTH = 240

#: Directories FlowMarshal owns or that no agent should be told to modify.
FORBIDDEN_PREFIXES = ("../", ".git/", ".flowmarshal/")
FORBIDDEN_EXACT = (".git", ".flowmarshal")

_WILDCARD = re.compile(r"[*?\[\]]")
_DRIVE_LETTER = re.compile(r"^[A-Za-z]:")


class PathClaimMode(StrEnum):
    """What an assignment intends to do with a scope."""

    OWNER = "OWNER"
    """Primary responsibility. Two assignments may not both own overlapping scopes."""

    SHARED = "SHARED"
    """Several assignments may modify it. Allowed, but flagged as conflict risk."""

    READ_ONLY = "READ_ONLY"
    """Needed for reference, not expected to be modified."""


class OverlapKind(StrEnum):
    """How confident the analyser is that two scopes intersect."""

    NONE = "NONE"
    """They provably cannot match the same file."""

    CERTAIN = "CERTAIN"
    """They provably can."""

    UNCERTAIN = "UNCERTAIN"
    """The wildcards are too involved to decide. Never assumed independent."""


def normalise_pattern(raw: str) -> str:
    """Validate a claim pattern and return its canonical form.

    Patterns are repository-relative and use ``/`` as separator, whatever the
    host platform does. Backslashes are converted rather than rejected: a plan
    written on Windows will contain them, and refusing would be pedantry.

    Supported syntax, deliberately small:

    ==================  ==========================================
    ``docs/guide.md``   exactly that file
    ``backend/*``       direct children of ``backend``
    ``backend/**``      everything under ``backend``, recursively
    ``src/*/tests``     one path segment matched by ``*``
    ==================  ==========================================

    Raises:
        ValueError: The pattern is empty, absolute, escapes the repository,
            names a forbidden directory, or is too long.
    """
    if "\x00" in raw:
        msg = "path patterns may not contain NUL"
        raise ValueError(msg)

    pattern = raw.strip().replace("\\", "/")
    if not pattern:
        msg = "path pattern is empty"
        raise ValueError(msg)
    if len(pattern) > MAX_PATTERN_LENGTH:
        msg = f"path pattern is {len(pattern)} characters, over the {MAX_PATTERN_LENGTH} limit"
        raise ValueError(msg)
    if _DRIVE_LETTER.match(pattern):
        msg = f"{raw!r} is an absolute Windows path; patterns are repository-relative"
        raise ValueError(msg)
    if pattern.startswith("/"):
        msg = f"{raw!r} is absolute; patterns are repository-relative"
        raise ValueError(msg)

    # Collapse "./" and duplicated separators before checking for traversal, so
    # "a/./../b" cannot slip through.
    segments = [part for part in pattern.split("/") if part not in {"", "."}]
    if any(part == ".." for part in segments):
        msg = f"{raw!r} escapes the repository with '..'"
        raise ValueError(msg)
    if not segments:
        msg = f"{raw!r} does not name anything"
        raise ValueError(msg)

    normalised = "/".join(segments)
    lowered = normalised.lower()
    if lowered in FORBIDDEN_EXACT or lowered.startswith(FORBIDDEN_PREFIXES):
        msg = (
            f"{raw!r} points at {normalised.split('/')[0]!r}, which FlowMarshal owns or which "
            f"no agent should be asked to modify"
        )
        raise ValueError(msg)

    return normalised


class PathClaim(BaseModel):
    """One scope an assignment declares an interest in."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pattern: str = Field(min_length=1)
    mode: PathClaimMode = PathClaimMode.OWNER
    note: str | None = None

    @field_validator("pattern")
    @classmethod
    def _normalise(cls, value: str) -> str:
        return normalise_pattern(value)

    @property
    def scope(self) -> PathScope:
        """The analysable form of this pattern."""
        return PathScope.parse(self.pattern)


@dataclass(frozen=True, slots=True)
class PathScope:
    """A pattern broken down for comparison."""

    pattern: str
    segments: tuple[str, ...]

    @classmethod
    def parse(cls, pattern: str) -> PathScope:
        """Split a normalised pattern into segments."""
        return cls(pattern=pattern, segments=tuple(pattern.split("/")))

    @property
    def literal_prefix(self) -> tuple[str, ...]:
        """Leading segments that contain no wildcard.

        Two scopes whose literal prefixes diverge cannot match the same file,
        which is what makes the cheap rejection safe.
        """
        prefix: list[str] = []
        for segment in self.segments:
            if _WILDCARD.search(segment):
                break
            prefix.append(segment)
        return tuple(prefix)

    @property
    def is_recursive(self) -> bool:
        """True when the pattern ends in ``**`` and so covers a whole subtree."""
        return self.segments[-1] == "**"

    @property
    def is_literal(self) -> bool:
        """True when the pattern names exactly one path."""
        return len(self.literal_prefix) == len(self.segments)

    @property
    def is_simple(self) -> bool:
        """True when the pattern is a literal path or a literal prefix plus ``**``.

        Anything else - a wildcard in the middle, ``?``, a character class -
        goes down the uncertain route.
        """
        if self.is_literal:
            return True
        return self.is_recursive and len(self.literal_prefix) == len(self.segments) - 1


def _is_ancestor_or_equal(shorter: tuple[str, ...], longer: tuple[str, ...]) -> bool:
    return len(shorter) <= len(longer) and longer[: len(shorter)] == shorter


def _prefixes_are_related(left: tuple[str, ...], right: tuple[str, ...]) -> bool:
    return _is_ancestor_or_equal(left, right) or _is_ancestor_or_equal(right, left)


def classify_overlap(left: PathScope, right: PathScope) -> OverlapKind:
    """Decide whether two scopes can match the same file.

    Returns :attr:`OverlapKind.UNCERTAIN` rather than guessing. The cases it
    decides confidently are the ones that matter in practice: identical
    patterns, a file inside a claimed subtree, and one subtree inside another.
    """
    if left.pattern == right.pattern:
        return OverlapKind.CERTAIN

    left_prefix = left.literal_prefix
    right_prefix = right.literal_prefix

    # Different top-level directories can never collide, whatever the wildcards
    # further down do.
    if not _prefixes_are_related(left_prefix, right_prefix):
        return OverlapKind.NONE

    if not (left.is_simple and right.is_simple):
        return OverlapKind.UNCERTAIN

    # Two distinct concrete paths that are not the same file.
    if left.is_literal and right.is_literal:
        return OverlapKind.NONE

    # A subtree swallows anything nested under its root, file or subtree alike.
    if left.is_recursive and _is_ancestor_or_equal(left_prefix, right_prefix):
        return OverlapKind.CERTAIN
    if right.is_recursive and _is_ancestor_or_equal(right_prefix, left_prefix):
        return OverlapKind.CERTAIN

    return OverlapKind.UNCERTAIN
