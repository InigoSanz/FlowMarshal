"""Branch naming policy and ``git worktree list --porcelain`` parsing."""

from __future__ import annotations

from pathlib import Path

import pytest

from flowmarshal.domain.branch_policy import BranchNamePolicy
from flowmarshal.errors import InvalidBranchNameError
from flowmarshal.git.cli_client import parse_worktree_porcelain

TASK = "FM-20260806-AB12CD34"
WORKSPACE = "WS-EF56GH78"


@pytest.fixture
def policy() -> BranchNamePolicy:
    return BranchNamePolicy()


# --------------------------------------------------------------------------- #
# Branch names
# --------------------------------------------------------------------------- #


def test_a_workspace_branch_follows_the_documented_format(policy) -> None:
    assert policy.for_workspace(TASK, WORKSPACE) == "flowmarshal/fm-20260806-ab12cd34/ws-ef56gh78"


def test_an_integration_branch_is_named_after_the_task(policy) -> None:
    assert policy.for_integration(TASK) == "flowmarshal/fm-20260806-ab12cd34/integration"


def test_branch_names_are_deterministic(policy) -> None:
    assert policy.for_workspace(TASK, WORKSPACE) == policy.for_workspace(TASK, WORKSPACE)


def test_the_task_title_never_reaches_the_branch_name(policy) -> None:
    """Names come from identifiers only, so a title cannot leak into shared history."""
    branch = policy.for_workspace(TASK, WORKSPACE)

    assert " " not in branch
    assert branch.isascii()
    assert branch.islower()


def test_ownership_is_answerable_without_a_registry(policy) -> None:
    assert policy.owns(policy.for_workspace(TASK, WORKSPACE))
    assert not policy.owns("main")
    assert not policy.owns("feature/algo")


@pytest.mark.parametrize(
    "branch",
    [
        "",
        "flowmarshal/con espacio/ws-1",
        "flowmarshal/cañón/ws-1",
        "flowmarshal/-leading/ws-1",
        "flowmarshal/ws.lock",
        "sinnamespace",
        " flowmarshal/a/b",
    ],
)
def test_unsafe_names_are_refused(policy, branch: str) -> None:
    with pytest.raises(InvalidBranchNameError):
        policy.validate(branch)


@pytest.mark.parametrize("reserved", ["con", "prn", "aux", "nul", "com1", "lpt9"])
def test_reserved_windows_device_names_are_refused(policy, reserved: str) -> None:
    """Loose refs become path components, and Windows refuses these outright."""
    with pytest.raises(InvalidBranchNameError, match="reserved Windows device name"):
        policy.validate(f"flowmarshal/{reserved}/ws-1")


def test_an_overlong_name_is_refused() -> None:
    policy = BranchNamePolicy(max_length=20)

    with pytest.raises(InvalidBranchNameError, match="over the 20"):
        policy.validate("flowmarshal/fm-20260806-ab12cd34/ws-ef56gh78")


def test_a_valid_name_passes(policy) -> None:
    policy.validate("flowmarshal/fm-20260806-ab12cd34/ws-ef56gh78")


# --------------------------------------------------------------------------- #
# Worktree porcelain
# --------------------------------------------------------------------------- #


def test_parses_the_newline_form() -> None:
    payload = (
        "worktree /repo\nHEAD abc123\nbranch refs/heads/main\n"
        "\n"
        "worktree /repo/w/ws1\nHEAD def456\nbranch refs/heads/flowmarshal/t/ws-1\n"
        "\n"
    )

    worktrees = parse_worktree_porcelain(payload)

    assert len(worktrees) == 2
    assert worktrees[0].path == Path("/repo")
    assert worktrees[0].head == "abc123"
    assert worktrees[0].branch == "main", "the refs/heads/ prefix should be stripped"
    assert worktrees[1].branch == "flowmarshal/t/ws-1"


def test_parses_the_nul_separated_form() -> None:
    payload = (
        "worktree /repo\0HEAD abc123\0branch refs/heads/main\0\0"
        "worktree /repo/w/ws1\0HEAD def456\0branch refs/heads/feature\0\0"
    )

    worktrees = parse_worktree_porcelain(payload)

    assert [item.branch for item in worktrees] == ["main", "feature"]
    assert [str(item.path) for item in worktrees] == [str(Path("/repo")), str(Path("/repo/w/ws1"))]


def test_parses_paths_with_spaces_and_accents() -> None:
    payload = "worktree /Repositorio Personal/pedidos api\0HEAD abc\0branch refs/heads/main\0\0"

    worktrees = parse_worktree_porcelain(payload)

    assert worktrees[0].path == Path("/Repositorio Personal/pedidos api")


def test_flags_are_recognised() -> None:
    payload = (
        "worktree /repo\0bare\0\0"
        "worktree /repo/w/a\0HEAD abc\0detached\0\0"
        "worktree /repo/w/b\0HEAD def\0branch refs/heads/x\0locked\0"
        "prunable gitdir file removed\0\0"
    )

    worktrees = parse_worktree_porcelain(payload)

    assert worktrees[0].is_bare
    assert worktrees[1].is_detached
    assert worktrees[1].branch is None
    assert worktrees[2].is_locked
    assert worktrees[2].is_prunable


def test_an_empty_listing_is_empty() -> None:
    assert parse_worktree_porcelain("") == ()
    assert parse_worktree_porcelain("\0\0") == ()


def test_a_record_without_a_trailing_separator_is_still_parsed() -> None:
    """Real git output does not always end with the blank record."""
    payload = "worktree /repo\nHEAD abc\nbranch refs/heads/main"

    worktrees = parse_worktree_porcelain(payload)

    assert len(worktrees) == 1
    assert worktrees[0].branch == "main"
