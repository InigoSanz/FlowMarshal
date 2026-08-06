"""``GitCliClient`` against real, temporary repositories.

Nothing here talks to a remote server; the repositories are created, used and
thrown away inside a directory whose name contains a space.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from flowmarshal.domain.process import ProcessRequest
from flowmarshal.git.cli_client import GitCliClient
from flowmarshal.processes.asyncio_runner import AsyncioProcessRunner

pytestmark = [
    pytest.mark.requires_git,
    pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed"),
]


@pytest.fixture
def runner() -> AsyncioProcessRunner:
    return AsyncioProcessRunner()


@pytest.fixture
def client(runner: AsyncioProcessRunner) -> GitCliClient:
    return GitCliClient(runner)


async def git(runner: AsyncioProcessRunner, cwd: Path, *arguments: str) -> None:
    """Run a git command and fail loudly if it did not work."""
    result = await runner.run(ProcessRequest(command=["git", *arguments], cwd=cwd, env=GIT_ENV))
    assert result.succeeded, f"git {' '.join(arguments)} failed: {result.stderr or result.detail}"


#: Keeps the developer's global git configuration and hooks out of the test.
GIT_ENV = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "FlowMarshal Test",
    "GIT_AUTHOR_EMAIL": "test@flowmarshal.invalid",
    "GIT_COMMITTER_NAME": "FlowMarshal Test",
    "GIT_COMMITTER_EMAIL": "test@flowmarshal.invalid",
}


@pytest.fixture
async def repository(runner: AsyncioProcessRunner, path_with_spaces: Path) -> Path:
    """A repository with one commit, on branch ``main``."""
    repo = path_with_spaces / "pedidos api"
    repo.mkdir()

    await git(runner, repo, "init", "--initial-branch=main")
    await git(runner, repo, "config", "user.name", "FlowMarshal Test")
    await git(runner, repo, "config", "user.email", "test@flowmarshal.invalid")
    (repo / "README.md").write_text("# pedidos api\n", encoding="utf-8")
    await git(runner, repo, "add", "README.md")
    await git(runner, repo, "commit", "-m", "Initial commit")

    return repo


async def test_version_is_reported(client: GitCliClient) -> None:
    version = await client.version()

    assert version is not None
    assert version.startswith("git version")


async def test_outside_a_repository_everything_is_none(
    client: GitCliClient, path_with_spaces: Path
) -> None:
    assert await client.repository_root(path_with_spaces) is None
    assert await client.describe(path_with_spaces) is None


async def test_describes_a_real_repository(client: GitCliClient, repository: Path) -> None:
    info = await client.describe(repository)

    assert info is not None
    assert info.root.resolve() == repository.resolve()
    assert info.name == "pedidos api"
    assert info.branch == "main"
    assert info.head is not None
    assert len(info.head) >= 7
    assert info.origin_url is None
    assert info.pending_changes == 0
    assert not info.is_dirty


async def test_detects_pending_changes(
    client: GitCliClient, runner: AsyncioProcessRunner, repository: Path
) -> None:
    (repository / "README.md").write_text("# changed\n", encoding="utf-8")
    (repository / "nuevo archivo.txt").write_text("x\n", encoding="utf-8")

    info = await client.describe(repository)

    assert info is not None
    assert info.pending_changes == 2
    assert info.is_dirty


async def test_reads_the_origin_remote(
    client: GitCliClient, runner: AsyncioProcessRunner, repository: Path
) -> None:
    url = "ssh://git@servidor/proyectos/pedidos-api.git"
    await git(runner, repository, "remote", "add", "origin", url)

    info = await client.describe(repository)

    assert info is not None
    assert info.origin_url == url


async def test_a_subdirectory_resolves_to_the_repository_root(
    client: GitCliClient, repository: Path
) -> None:
    nested = repository / "src main" / "java"
    nested.mkdir(parents=True)

    root = await client.repository_root(nested)

    assert root is not None
    assert root.resolve() == repository.resolve()


async def test_a_repository_without_commits(
    client: GitCliClient, runner: AsyncioProcessRunner, path_with_spaces: Path
) -> None:
    repo = path_with_spaces / "sin commits"
    repo.mkdir()
    await git(runner, repo, "init", "--initial-branch=develop")

    info = await client.describe(repo)

    assert info is not None
    assert info.branch == "develop"
    assert info.head is None
    assert info.pending_changes == 0


async def test_a_detached_head_reports_no_branch(
    client: GitCliClient, runner: AsyncioProcessRunner, repository: Path
) -> None:
    info = await client.describe(repository)
    assert info is not None and info.head is not None
    await git(runner, repository, "checkout", "--detach", info.head)

    detached = await client.describe(repository)

    assert detached is not None
    assert detached.branch is None
