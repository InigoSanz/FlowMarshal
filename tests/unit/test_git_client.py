"""``GitCliClient`` driven entirely by a fake runner.

These tests pin the exact argument lists sent to git: a regression that turns
one of them back into a concatenated string would fail here.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from flowmarshal.domain.process import ProcessOutcome
from flowmarshal.git.cli_client import GitCliClient
from flowmarshal.processes.fake import FakeProcessRunner

REPO = Path("C:\\Repositorio Personal\\pedidos-api")


@pytest.fixture
def runner() -> FakeProcessRunner:
    return FakeProcessRunner()


@pytest.fixture
def client(runner: FakeProcessRunner) -> GitCliClient:
    return GitCliClient(runner)


def register_clean_repository(runner: FakeProcessRunner) -> None:
    runner.register(["git", "rev-parse", "--show-toplevel"], stdout=f"{REPO}\n")
    runner.register(["git", "rev-parse", "--abbrev-ref", "HEAD"], stdout="develop\n")
    runner.register(["git", "rev-parse", "--short", "HEAD"], stdout="716e9d2\n")
    runner.register(
        ["git", "remote", "get-url", "origin"],
        stdout="ssh://git@servidor/proyectos/pedidos-api.git\n",
    )
    runner.register(["git", "status", "--porcelain"], stdout="")


async def test_version_when_git_is_present(runner, client) -> None:
    runner.register(["git", "--version"], stdout="git version 2.48.1.windows.1\n")

    assert await client.version() == "git version 2.48.1.windows.1"
    assert runner.commands == (("git", "--version"),)


async def test_version_is_none_when_git_is_absent(runner, client) -> None:
    runner.register_missing("git")

    assert await client.version() is None


async def test_describe_outside_a_repository(runner, client) -> None:
    runner.register(
        ["git", "rev-parse", "--show-toplevel"],
        exit_code=128,
        stderr="fatal: not a git repository (or any of the parent directories): .git\n",
    )

    assert await client.describe(Path("C:\\temp")) is None
    assert await client.repository_root(Path("C:\\temp")) is None


async def test_describe_when_git_is_not_installed(runner, client) -> None:
    runner.register_missing("git")

    assert await client.describe(Path("C:\\temp")) is None


async def test_describe_a_clean_repository(runner, client) -> None:
    register_clean_repository(runner)

    info = await client.describe(REPO)

    assert info is not None
    assert info.root == REPO
    assert info.name == "pedidos-api"
    assert info.branch == "develop"
    assert info.head == "716e9d2"
    assert info.origin_url == "ssh://git@servidor/proyectos/pedidos-api.git"
    assert info.pending_changes == 0
    assert not info.is_dirty


async def test_describe_counts_pending_changes(runner, client) -> None:
    register_clean_repository(runner)
    runner.register(
        ["git", "status", "--porcelain"],
        stdout=" M src/app.py\n?? notes.txt\nA  tests/test_app.py\n",
    )

    info = await client.describe(REPO)

    assert info is not None
    assert info.pending_changes == 3
    assert info.is_dirty


async def test_detached_head_reports_no_branch(runner, client) -> None:
    register_clean_repository(runner)
    runner.register(["git", "rev-parse", "--abbrev-ref", "HEAD"], stdout="HEAD\n")

    info = await client.describe(REPO)

    assert info is not None
    assert info.branch is None
    assert info.head == "716e9d2"


async def test_an_unborn_branch_falls_back_to_symbolic_ref(runner, client) -> None:
    """A freshly ``git init``-ed repository has a branch but no commit."""
    runner.register(["git", "rev-parse", "--show-toplevel"], stdout=f"{REPO}\n")
    runner.register(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        exit_code=128,
        stderr="fatal: ambiguous argument 'HEAD'\n",
    )
    runner.register(["git", "symbolic-ref", "--short", "HEAD"], stdout="main\n")
    runner.register(["git", "rev-parse", "--short", "HEAD"], exit_code=128)
    runner.register(["git", "remote", "get-url", "origin"], exit_code=2)
    runner.register(["git", "status", "--porcelain"], stdout="")

    info = await client.describe(REPO)

    assert info is not None
    assert info.branch == "main"
    assert info.head is None
    assert info.origin_url is None


async def test_a_missing_origin_is_not_an_error(runner, client) -> None:
    register_clean_repository(runner)
    runner.register(
        ["git", "remote", "get-url", "origin"],
        exit_code=2,
        stderr="error: No such remote 'origin'\n",
    )

    info = await client.describe(REPO)

    assert info is not None
    assert info.origin_url is None


async def test_every_command_is_an_argument_list(runner, client) -> None:
    register_clean_repository(runner)

    await client.describe(REPO)

    assert runner.commands == (
        ("git", "rev-parse", "--show-toplevel"),
        ("git", "rev-parse", "--abbrev-ref", "HEAD"),
        ("git", "rev-parse", "--short", "HEAD"),
        ("git", "remote", "get-url", "origin"),
        ("git", "status", "--porcelain"),
    )
    for invocation in runner.invocations:
        assert invocation.cwd == REPO


async def test_a_custom_git_executable_is_used(runner) -> None:
    client = GitCliClient(runner, executable="C:\\Program Files\\Git\\cmd\\git.exe")
    runner.register(["C:\\Program Files\\Git\\cmd\\git.exe", "--version"], stdout="git version 2\n")

    assert await client.version() == "git version 2"


async def test_a_timed_out_status_does_not_crash_describe(runner, client) -> None:
    register_clean_repository(runner)
    runner.register(["git", "status", "--porcelain"], outcome=ProcessOutcome.TIMED_OUT)

    info = await client.describe(REPO)

    assert info is not None
    assert info.pending_changes == 0
