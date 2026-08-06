"""Worktree path construction and the managed-root whitelist.

The whitelist is what stands in front of every destructive operation, so it is
tested from both directions: what it must allow, and what it must refuse.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from flowmarshal.errors import WorkspacePathError, WorkspacePathTooLongError
from flowmarshal.storage.workspace_paths import (
    WorkspacePathPolicy,
    is_reparse_point,
    repository_fingerprint,
    same_path,
)

windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows-specific path behaviour")
posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX-specific symlink behaviour")

TASK = "FM-20260806-AB12CD34"
WORKSPACE = "WS-EF56GH78"


@pytest.fixture
def policy(path_with_spaces: Path) -> WorkspacePathPolicy:
    root = path_with_spaces / "w"
    root.mkdir()
    return WorkspacePathPolicy(root=root)


# --------------------------------------------------------------------------- #
# Fingerprints
# --------------------------------------------------------------------------- #


def test_the_fingerprint_is_deterministic(path_with_spaces: Path) -> None:
    assert repository_fingerprint(path_with_spaces) == repository_fingerprint(path_with_spaces)


def test_different_repositories_get_different_fingerprints(tmp_path: Path) -> None:
    first = tmp_path / "pedidos api"
    second = tmp_path / "facturas api"
    first.mkdir()
    second.mkdir()

    assert repository_fingerprint(first) != repository_fingerprint(second)


def test_the_fingerprint_does_not_leak_the_path(path_with_spaces: Path) -> None:
    fingerprint = repository_fingerprint(path_with_spaces)

    assert path_with_spaces.name not in fingerprint
    assert len(fingerprint) == 12
    assert fingerprint.isalnum()


@windows_only
def test_the_fingerprint_ignores_case_on_windows(tmp_path: Path) -> None:
    """``C:\\Repos\\app`` and ``c:\\repos\\app`` are the same directory."""
    target = tmp_path / "Pedidos"
    target.mkdir()

    assert repository_fingerprint(target) == repository_fingerprint(Path(str(target).upper()))


# --------------------------------------------------------------------------- #
# Building paths
# --------------------------------------------------------------------------- #


def test_the_layout_is_short_and_nested_by_repository(policy, path_with_spaces) -> None:
    path = policy.workspace_dir(path_with_spaces, TASK, WORKSPACE)

    assert path.parent.parent.parent == policy.root
    assert path.name == "ef56gh78"
    assert path.parent.name == "20260806-ab12cd34"
    # The constant "FM-"/"WS-" prefixes buy nothing in a path budget.
    assert "FM-" not in str(path)
    assert "WS-" not in str(path)


def test_two_workspaces_of_one_task_share_a_parent(policy, path_with_spaces) -> None:
    first = policy.workspace_dir(path_with_spaces, TASK, "WS-11111111")
    second = policy.workspace_dir(path_with_spaces, TASK, "WS-22222222")

    assert first.parent == second.parent
    assert first != second


def test_the_same_task_id_in_two_repositories_does_not_collide(policy, tmp_path) -> None:
    first = tmp_path / "uno"
    second = tmp_path / "dos"
    first.mkdir()
    second.mkdir()

    assert policy.workspace_dir(first, TASK, WORKSPACE) != policy.workspace_dir(
        second, TASK, WORKSPACE
    )


def test_a_workable_length_is_accepted(policy, path_with_spaces) -> None:
    policy.ensure_length_is_workable(policy.workspace_dir(path_with_spaces, TASK, WORKSPACE))


def test_an_excessive_length_is_refused(path_with_spaces: Path) -> None:
    policy = WorkspacePathPolicy(root=path_with_spaces / "w", warning_threshold=10)

    with pytest.raises(WorkspacePathTooLongError) as excinfo:
        policy.ensure_length_is_workable(policy.workspace_dir(path_with_spaces, TASK, WORKSPACE))

    message = str(excinfo.value)
    assert "260 characters" in message
    assert "workspace.root" in message
    assert "path_warning_threshold" in message


def test_a_custom_root_is_honoured(tmp_path: Path) -> None:
    custom = tmp_path / "w"
    custom.mkdir()
    policy = WorkspacePathPolicy(root=custom)

    assert policy.workspace_dir(tmp_path, TASK, WORKSPACE).is_relative_to(custom)


# --------------------------------------------------------------------------- #
# The whitelist
# --------------------------------------------------------------------------- #


def test_a_path_inside_the_root_is_allowed(policy, path_with_spaces) -> None:
    target = policy.workspace_dir(path_with_spaces, TASK, WORKSPACE)
    target.mkdir(parents=True)

    assert policy.is_managed(target)
    assert policy.ensure_managed(target) == target.resolve()


def test_a_path_that_does_not_exist_yet_is_still_judged(policy, path_with_spaces) -> None:
    assert policy.is_managed(policy.workspace_dir(path_with_spaces, TASK, WORKSPACE))


def test_a_path_outside_the_root_is_refused(policy, tmp_path) -> None:
    with pytest.raises(WorkspacePathError) as excinfo:
        policy.ensure_managed(tmp_path / "otro sitio")

    assert "outside the managed workspace root" in str(excinfo.value)


def test_the_managed_root_itself_is_refused(policy) -> None:
    with pytest.raises(WorkspacePathError) as excinfo:
        policy.ensure_managed(policy.root)

    assert "the managed workspace root itself" in str(excinfo.value)


def test_a_traversal_out_of_the_root_is_refused(policy) -> None:
    with pytest.raises(WorkspacePathError):
        policy.ensure_managed(policy.root / ".." / ".." / "escape")


def test_a_traversal_that_lands_back_inside_is_allowed(policy) -> None:
    """Resolution happens first, so how the path was written does not matter."""
    inside = policy.root / "sub" / ".." / "otro"

    assert policy.is_managed(inside)


def test_an_empty_path_is_refused(policy) -> None:
    with pytest.raises(WorkspacePathError) as excinfo:
        policy.ensure_managed(Path("   "))

    assert "empty" in str(excinfo.value)


@windows_only
def test_case_differences_do_not_defeat_the_root_check(path_with_spaces: Path) -> None:
    root = path_with_spaces / "w"
    root.mkdir()
    policy = WorkspacePathPolicy(root=Path(str(root).upper()))

    assert policy.is_managed(root / "algo")


@posix_only
def test_a_symlink_escaping_the_root_is_refused(policy, tmp_path) -> None:
    outside = tmp_path / "fuera"
    outside.mkdir()
    link = policy.root / "puente"
    link.symlink_to(outside, target_is_directory=True)

    with pytest.raises(WorkspacePathError):
        policy.ensure_managed(link / "victima")


@posix_only
def test_a_symlink_inside_the_root_is_still_refused(policy) -> None:
    """Even a link that stays inside is refused: it can be repointed later."""
    real = policy.root / "real"
    real.mkdir()
    link = policy.root / "enlace"
    link.symlink_to(real, target_is_directory=True)

    with pytest.raises(WorkspacePathError) as excinfo:
        policy.ensure_managed(link)

    assert "reparse point" in str(excinfo.value) or "outside" in str(excinfo.value)


@windows_only
def test_a_junction_is_detected_as_a_reparse_point(policy, tmp_path) -> None:
    """Junctions are how a path inside the root can point somewhere else.

    ``Path.is_symlink()`` does not report them, which is why the check reads the
    file attributes instead.
    """
    outside = tmp_path / "fuera"
    outside.mkdir()
    junction = policy.root / "puente"

    import subprocess

    completed = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        pytest.skip("this account cannot create junctions")

    assert is_reparse_point(junction)
    with pytest.raises(WorkspacePathError):
        policy.ensure_managed(junction / "victima")


def test_a_plain_directory_is_not_a_reparse_point(policy) -> None:
    plain = policy.root / "normal"
    plain.mkdir()

    assert not is_reparse_point(plain)


def test_a_missing_path_is_not_a_reparse_point(policy) -> None:
    assert not is_reparse_point(policy.root / "no existe")


# --------------------------------------------------------------------------- #
# Comparison
# --------------------------------------------------------------------------- #


def test_same_path_normalises(tmp_path: Path) -> None:
    assert same_path(tmp_path / "a" / ".." / "b", tmp_path / "b")
    assert not same_path(tmp_path / "a", tmp_path / "b")


@windows_only
def test_same_path_ignores_case_on_windows(tmp_path: Path) -> None:
    assert same_path(tmp_path / "Pedidos", tmp_path / "pedidos")
