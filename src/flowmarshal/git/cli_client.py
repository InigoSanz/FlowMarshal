"""Git access through the real ``git`` command (ADR-0002).

Every call is an argument list executed by a :class:`ProcessRunner`, so this
module launches nothing itself and is fully testable with
:class:`~flowmarshal.processes.fake.FakeProcessRunner`.
"""

from __future__ import annotations

import logging
from pathlib import Path

from flowmarshal.domain.git import GitClient, GitRepositoryInfo
from flowmarshal.domain.process import ProcessRequest, ProcessResult, ProcessRunner

__all__ = ["GitCliClient"]

logger = logging.getLogger(__name__)

#: ``git rev-parse --abbrev-ref HEAD`` reports this literal when HEAD is detached.
_DETACHED_HEAD = "HEAD"


class GitCliClient(GitClient):
    """Read-only Git queries needed by phase 1."""

    __slots__ = ("_executable", "_runner", "_timeout_seconds")

    def __init__(
        self,
        runner: ProcessRunner,
        *,
        executable: str = "git",
        timeout_seconds: float = 20.0,
    ) -> None:
        """
        Args:
            runner: The only way this client touches the OS.
            executable: Git command name or absolute path.
            timeout_seconds: Per-command timeout. Git on a cold network share
                can be slow, but it must never hang ``flowmarshal doctor``.
        """
        self._runner = runner
        self._executable = executable
        self._timeout_seconds = timeout_seconds

    async def version(self) -> str | None:
        result = await self._git(["--version"])
        if not result.succeeded:
            return None
        return result.first_stdout_line() or None

    async def repository_root(self, cwd: Path) -> Path | None:
        result = await self._git(["rev-parse", "--show-toplevel"], cwd=cwd)
        if not result.succeeded:
            return None
        line = result.first_stdout_line()
        if not line:
            return None
        # git prints forward slashes even on Windows; Path normalises them.
        return Path(line)

    async def describe(self, cwd: Path) -> GitRepositoryInfo | None:
        root = await self.repository_root(cwd)
        if root is None:
            return None

        return GitRepositoryInfo(
            root=root,
            branch=await self._current_branch(cwd),
            head=await self._head_commit(cwd),
            origin_url=await self.remote_url(cwd),
            pending_changes=await self._pending_changes(cwd),
        )

    async def remote_url(self, cwd: Path, remote: str = "origin") -> str | None:
        """URL configured for ``remote``, or ``None`` when it does not exist."""
        result = await self._git(["remote", "get-url", remote], cwd=cwd)
        if not result.succeeded:
            return None
        return result.first_stdout_line() or None

    async def _current_branch(self, cwd: Path) -> str | None:
        result = await self._git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=cwd)
        if not result.succeeded:
            # Unborn branch: the repository exists but has no commit yet.
            return await self._unborn_branch(cwd)
        branch = result.first_stdout_line()
        if not branch or branch == _DETACHED_HEAD:
            return None
        return branch

    async def _unborn_branch(self, cwd: Path) -> str | None:
        result = await self._git(["symbolic-ref", "--short", "HEAD"], cwd=cwd)
        if not result.succeeded:
            return None
        return result.first_stdout_line() or None

    async def _head_commit(self, cwd: Path) -> str | None:
        result = await self._git(["rev-parse", "--short", "HEAD"], cwd=cwd)
        if not result.succeeded:
            return None
        return result.first_stdout_line() or None

    async def _pending_changes(self, cwd: Path) -> int:
        result = await self._git(["status", "--porcelain"], cwd=cwd)
        if not result.succeeded:
            logger.debug(
                "git status failed in %s (exit=%s): %s",
                cwd,
                result.exit_code,
                result.first_stderr_line(),
            )
            return 0
        return sum(1 for line in result.stdout.splitlines() if line.strip())

    async def _git(self, arguments: list[str], *, cwd: Path | None = None) -> ProcessResult:
        return await self._runner.run(
            ProcessRequest(
                command=[self._executable, *arguments],
                cwd=cwd,
                timeout_seconds=self._timeout_seconds,
            )
        )
