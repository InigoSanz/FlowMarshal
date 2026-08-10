"""Comparing what an agent actually changed against what it said it would.

Phase 4 let a plan declare path claims. Until an agent ran, they were a
statement of intent. Now they are checkable: after every execution FlowMarshal
compares the changed files against the assignment's claims.

**This is review, not containment.** Nothing here prevents a write, reverts one,
or deletes anything. The worktree is the security boundary
([ADR-0008](../../docs/adr/0008-git-worktrees-as-isolation-boundary.md)); this
is the report that says the agent went outside the lines it was given, so a
human can decide what that means before accepting the work.
"""

from __future__ import annotations

from enum import StrEnum
from fnmatch import fnmatchcase

from pydantic import BaseModel, ConfigDict, Field

from flowmarshal.domain.path_claims import PathClaim, PathClaimMode, normalise_pattern

__all__ = [
    "ScopeFinding",
    "ScopeFindingKind",
    "ScopeReport",
    "classify_change",
    "matches_pattern",
]


class ScopeFindingKind(StrEnum):
    """What a changed file means relative to the assignment's claims."""

    EXPECTED_CHANGE = "EXPECTED_CHANGE"
    """Inside a scope the assignment owns."""

    SHARED_CHANGE = "SHARED_CHANGE"
    """Inside a scope declared SHARED. Allowed, worth seeing."""

    READ_ONLY_VIOLATION = "READ_ONLY_VIOLATION"
    """Modified a path the assignment declared it would only read."""

    OUT_OF_SCOPE_CHANGE = "OUT_OF_SCOPE_CHANGE"
    """Outside every scope the assignment claimed."""

    OVERLAP_UNCERTAIN = "OVERLAP_UNCERTAIN"
    """The assignment claimed nothing, so nothing can be concluded."""

    @property
    def is_violation(self) -> bool:
        """True when this finding must be confirmed before accepting."""
        return self in {
            ScopeFindingKind.READ_ONLY_VIOLATION,
            ScopeFindingKind.OUT_OF_SCOPE_CHANGE,
        }


def matches_pattern(pattern: str, path: str) -> bool:
    """Whether a repository-relative ``path`` falls under ``pattern``.

    Supports the small syntax phase 4 defined: ``*`` matches within one segment,
    ``**`` matches any number of segments. Comparison is case-sensitive to match
    Git, which tracks paths case-sensitively even on Windows.
    """
    try:
        normalised = normalise_pattern(pattern)
    except ValueError:
        return False

    return _match_segments(
        normalised.split("/"), [part for part in path.replace("\\", "/").split("/") if part]
    )


def _match_segments(pattern: list[str], path: list[str]) -> bool:
    """Segment-wise glob match, with ``**`` spanning any number of segments."""
    if not pattern:
        return not path

    head, *rest = pattern
    if head == "**":
        if not rest:
            return True
        # Try consuming zero or more path segments before the rest of the pattern.
        return any(_match_segments(rest, path[index:]) for index in range(len(path) + 1))

    if not path:
        return False
    if not fnmatchcase(path[0], head):
        return False
    return _match_segments(rest, path[1:])


class ScopeFinding(BaseModel):
    """One changed path and what it means."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str = Field(min_length=1)
    kind: ScopeFindingKind
    matched_pattern: str | None = None
    detail: str = ""

    @property
    def is_violation(self) -> bool:
        """True when this finding blocks acceptance until confirmed."""
        return self.kind.is_violation


def classify_change(path: str, claims: list[PathClaim]) -> ScopeFinding:
    """Decide what one changed path means for an assignment.

    Ownership wins over sharing, and sharing over read-only: a path claimed both
    ways is judged by the strongest write claim, because that is the one that
    authorised the change.
    """
    if not claims:
        return ScopeFinding(
            path=path,
            kind=ScopeFindingKind.OVERLAP_UNCERTAIN,
            detail="the assignment declared no path claims, so nothing can be concluded",
        )

    matched: dict[PathClaimMode, str] = {}
    for claim in claims:
        if claim.mode not in matched and matches_pattern(claim.pattern, path):
            matched[claim.mode] = claim.pattern

    for mode, kind in (
        (PathClaimMode.OWNER, ScopeFindingKind.EXPECTED_CHANGE),
        (PathClaimMode.SHARED, ScopeFindingKind.SHARED_CHANGE),
    ):
        if mode in matched:
            return ScopeFinding(path=path, kind=kind, matched_pattern=matched[mode])

    if PathClaimMode.READ_ONLY in matched:
        return ScopeFinding(
            path=path,
            kind=ScopeFindingKind.READ_ONLY_VIOLATION,
            matched_pattern=matched[PathClaimMode.READ_ONLY],
            detail="the assignment declared this scope as reference only",
        )

    return ScopeFinding(
        path=path,
        kind=ScopeFindingKind.OUT_OF_SCOPE_CHANGE,
        detail="no claim of this assignment covers the path",
    )


class ScopeReport(BaseModel):
    """What one execution changed, judged against its claims."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    assignment_id: str = Field(min_length=1)
    execution_id: str | None = None
    findings: list[ScopeFinding] = Field(default_factory=list)
    unexpected_commits: list[str] = Field(default_factory=list)
    """Commits the agent created. FlowMarshal owns the branch lifecycle, so a
    commit made by an agent is reported and never removed automatically."""

    checked_paths: int = Field(default=0, ge=0)

    @property
    def violations(self) -> tuple[ScopeFinding, ...]:
        """Findings that block acceptance until a human confirms them."""
        return tuple(item for item in self.findings if item.is_violation)

    @property
    def uncertain(self) -> tuple[ScopeFinding, ...]:
        """Findings FlowMarshal could not judge."""
        return tuple(
            item for item in self.findings if item.kind is ScopeFindingKind.OVERLAP_UNCERTAIN
        )

    @property
    def requires_confirmation(self) -> bool:
        """True when accepting needs ``--accept-scope-warnings``."""
        return bool(self.violations) or bool(self.unexpected_commits)

    @property
    def is_clean(self) -> bool:
        """True when everything changed was inside the declared scope."""
        return not self.violations and not self.unexpected_commits and not self.uncertain

    def of_kind(self, kind: ScopeFindingKind) -> tuple[ScopeFinding, ...]:
        """Findings of one kind, in the order they were produced."""
        return tuple(item for item in self.findings if item.kind is kind)
