"""Post-execution scope checking, and the limits of secret redaction."""

from __future__ import annotations

import pytest

from flowmarshal.domain.path_claims import PathClaim, PathClaimMode
from flowmarshal.domain.redaction import REDACTED, RedactionPolicy
from flowmarshal.domain.scope import (
    ScopeFindingKind,
    ScopeReport,
    classify_change,
    matches_pattern,
)


def claim(pattern: str, mode: PathClaimMode = PathClaimMode.OWNER) -> PathClaim:
    return PathClaim(pattern=pattern, mode=mode)


# --------------------------------------------------------------------------- #
# Matching a concrete path against a claim
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("src/api/**", "src/api/orders.py", True),
        ("src/api/**", "src/api/deep/nested/file.py", True),
        ("src/api/**", "src/web/app.ts", False),
        ("src/*", "src/main.py", True),
        ("src/*", "src/api/orders.py", False),
        ("docs/guide.md", "docs/guide.md", True),
        ("docs/guide.md", "docs/other.md", False),
        ("src/*/tests", "src/api/tests", True),
        ("src/**/*.py", "src/a/b/c.py", True),
        ("src/api/**", "src\\api\\orders.py", True),
        ("**", "anything/at/all.txt", True),
    ],
)
def test_path_matching(pattern: str, path: str, expected: bool) -> None:
    assert matches_pattern(pattern, path) is expected


def test_an_invalid_pattern_matches_nothing_rather_than_everything() -> None:
    assert matches_pattern("../escape/**", "secrets.txt") is False


# --------------------------------------------------------------------------- #
# Classifying a change
# --------------------------------------------------------------------------- #


def test_a_change_inside_an_owned_scope_is_expected() -> None:
    finding = classify_change("src/api/orders.py", [claim("src/api/**")])

    assert finding.kind is ScopeFindingKind.EXPECTED_CHANGE
    assert not finding.is_violation


def test_a_change_in_a_shared_scope_is_reported_but_allowed() -> None:
    finding = classify_change("src/shared/util.py", [claim("src/shared/**", PathClaimMode.SHARED)])

    assert finding.kind is ScopeFindingKind.SHARED_CHANGE
    assert not finding.is_violation


def test_modifying_a_read_only_scope_is_a_violation() -> None:
    finding = classify_change("docs/api.md", [claim("docs/api.md", PathClaimMode.READ_ONLY)])

    assert finding.kind is ScopeFindingKind.READ_ONLY_VIOLATION
    assert finding.is_violation


def test_a_change_outside_every_claim_is_a_violation() -> None:
    finding = classify_change("infra/deploy.yaml", [claim("src/api/**")])

    assert finding.kind is ScopeFindingKind.OUT_OF_SCOPE_CHANGE
    assert finding.is_violation


def test_an_assignment_without_claims_yields_uncertainty_not_accusation() -> None:
    finding = classify_change("anything.py", [])

    assert finding.kind is ScopeFindingKind.OVERLAP_UNCERTAIN
    assert not finding.is_violation


def test_the_strongest_write_claim_wins() -> None:
    """A path claimed both ways was authorised by the write claim."""
    finding = classify_change(
        "src/api/orders.py",
        [claim("src/api/**", PathClaimMode.READ_ONLY), claim("src/api/orders.py")],
    )

    assert finding.kind is ScopeFindingKind.EXPECTED_CHANGE


# --------------------------------------------------------------------------- #
# The report
# --------------------------------------------------------------------------- #


def test_a_report_with_violations_requires_confirmation() -> None:
    report = ScopeReport(
        assignment_id="ASG-1",
        findings=[
            classify_change("src/api/a.py", [claim("src/api/**")]),
            classify_change("infra/b.yaml", [claim("src/api/**")]),
        ],
        checked_paths=2,
    )

    assert len(report.violations) == 1
    assert report.requires_confirmation
    assert not report.is_clean


def test_unexpected_commits_alone_require_confirmation() -> None:
    report = ScopeReport(assignment_id="ASG-1", unexpected_commits=["abc123 did a commit"])

    assert report.requires_confirmation
    assert not report.violations


def test_a_clean_report_needs_no_confirmation() -> None:
    report = ScopeReport(
        assignment_id="ASG-1",
        findings=[classify_change("src/api/a.py", [claim("src/api/**")])],
        checked_paths=1,
    )

    assert report.is_clean
    assert not report.requires_confirmation


# --------------------------------------------------------------------------- #
# Redaction, and what it cannot do
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "text",
    [
        "using sk-abcdefghijklmnopqrstuvwxyz012345",
        "Authorization: Bearer abcdefghijklmnop.qrstuv",
        "api_key = supersecretvalue",
        "token: ghp_abcdefghijklmnopqrstuvwxyz",
    ],
)
def test_known_secret_shapes_are_redacted(text: str) -> None:
    assert REDACTED in RedactionPolicy().redact_text(text)


def test_ordinary_text_is_left_alone() -> None:
    """A log full of [REDACTED] is read by nobody."""
    text = "Committed 1682f2229f68a4b3c9d0e1f2a3b4c5d6e7f8a9b0 after running pytest"

    assert RedactionPolicy().redact_text(text) == text


def test_a_secret_carrying_flag_keeps_its_name_and_loses_its_value() -> None:
    policy = RedactionPolicy()

    assert policy.redact_arguments(["cli", "--token", "abc123"]) == ("cli", "--token", REDACTED)
    assert policy.redact_arguments(["cli", "--token=abc123"]) == ("cli", f"--token={REDACTED}")


def test_redaction_is_configurable() -> None:
    policy = RedactionPolicy(patterns=(r"INTERNAL-[0-9]+",), secret_flags=("--house-key",))

    assert policy.redact_text("ticket INTERNAL-4242") == f"ticket {REDACTED}"
    assert policy.redact_arguments(["cli", "--house-key", "v"])[-1] == REDACTED


def test_an_arbitrary_secret_is_not_detectable_and_the_docs_say_so() -> None:
    """Stated as a limitation rather than pretended away."""
    text = "the password is correct-horse-battery-staple"

    assert RedactionPolicy().redact_text(text) == text
