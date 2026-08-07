"""Path claims and the conservative overlap analysis.

The interesting behaviour is the third answer: when the analyser cannot decide,
it must say so rather than assume the scopes are independent.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from flowmarshal.domain.path_claims import (
    MAX_PATTERN_LENGTH,
    OverlapKind,
    PathClaim,
    PathClaimMode,
    PathScope,
    classify_overlap,
    normalise_pattern,
)


def overlap(left: str, right: str) -> OverlapKind:
    return classify_overlap(PathScope.parse(left), PathScope.parse(right))


# --------------------------------------------------------------------------- #
# Normalisation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("src/api/**", "src/api/**"),
        ("src\\api\\**", "src/api/**"),
        ("./docs/guide.md", "docs/guide.md"),
        ("src//api///*.py", "src/api/*.py"),
        ("  backend/*  ", "backend/*"),
    ],
)
def test_normalises_separators_and_noise(raw: str, expected: str) -> None:
    assert normalise_pattern(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "/etc/passwd",
        "C:/Windows/System32",
        "c:\\windows",
        "../outside/**",
        "src/../../escape",
        ".git",
        ".git/config",
        ".flowmarshal/state.yaml",
        "with\x00nul",
    ],
)
def test_rejects_patterns_that_leave_the_repository_or_touch_reserved_paths(raw: str) -> None:
    with pytest.raises(ValueError):
        normalise_pattern(raw)


def test_rejects_an_absurdly_long_pattern() -> None:
    with pytest.raises(ValueError, match="over the"):
        normalise_pattern("a/" * MAX_PATTERN_LENGTH)


def test_a_claim_normalises_its_pattern() -> None:
    claim = PathClaim(pattern="src\\api\\**", mode=PathClaimMode.OWNER)

    assert claim.pattern == "src/api/**"
    assert claim.scope.is_recursive


def test_a_claim_with_an_invalid_pattern_is_refused() -> None:
    with pytest.raises(ValidationError):
        PathClaim(pattern="../secrets/**")


# --------------------------------------------------------------------------- #
# Scope shape
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("pattern", "literal", "simple", "recursive"),
    [
        ("docs/guide.md", True, True, False),
        ("src/api/**", False, True, True),
        ("src/*", False, False, False),
        ("src/*/handlers/*.py", False, False, False),
        ("src/**/*.py", False, False, False),
    ],
)
def test_scope_classification(pattern: str, literal: bool, simple: bool, recursive: bool) -> None:
    scope = PathScope.parse(pattern)

    assert scope.is_literal is literal
    assert scope.is_simple is simple
    assert scope.is_recursive is recursive


# --------------------------------------------------------------------------- #
# Overlap
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("src/api/**", "src/api/**"),
        ("src/api/**", "src/api/orders.py"),
        ("src/api/**", "src/api/handlers/**"),
        ("src/**", "src/web/app.ts"),
    ],
)
def test_certain_overlap(left: str, right: str) -> None:
    assert overlap(left, right) is OverlapKind.CERTAIN
    assert overlap(right, left) is OverlapKind.CERTAIN


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("src/api/**", "src/web/**"),
        ("docs/guide.md", "docs/reference.md"),
        ("backend/*", "frontend/*"),
        ("src/api/orders.py", "src/api/customers.py"),
    ],
)
def test_no_overlap(left: str, right: str) -> None:
    assert overlap(left, right) is OverlapKind.NONE
    assert overlap(right, left) is OverlapKind.NONE


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("src/*/handlers/*.py", "src/api/**/*.py"),
        ("src/*", "src/api/orders.py"),
        ("src/?pi/**", "src/api/**"),
        ("src/[ab]pi/*", "src/api/*"),
    ],
)
def test_uncertain_overlap_is_never_reported_as_independent(left: str, right: str) -> None:
    assert overlap(left, right) is OverlapKind.UNCERTAIN
    assert overlap(right, left) is OverlapKind.UNCERTAIN


def test_a_shared_top_level_directory_alone_does_not_mean_overlap() -> None:
    """``src`` in common is not enough; the analyser looks further down."""
    assert overlap("src/api/orders.py", "src/web/app.ts") is OverlapKind.NONE
