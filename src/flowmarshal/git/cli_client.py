"""Git access through the real ``git`` command (ADR-0002).

Every call is an argument list executed by a :class:`ProcessRunner`, so this
module launches nothing itself and is fully testable with
:class:`~flowmarshal.processes.fake.FakeProcessRunner`.
"""

from __future__ import annotations

import logging
from pathlib import Path

from flowmarshal.domain.git import GitClient, GitFileChange, GitRepositoryInfo
from flowmarshal.domain.process import ProcessOutcome, ProcessRequest, ProcessResult, ProcessRunner
from flowmarshal.errors import CheckpointError

__all__ = ["GitCliClient", "parse_porcelain_z"]

logger = logging.getLogger(__name__)

#: ``git rev-parse --abbrev-ref HEAD`` reports this literal when HEAD is detached.
_DETACHED_HEAD = "HEAD"

#: Status letters that carry a second, original path in ``-z`` output.
_RENAME_LIKE = frozenset({"R", "C"})

#: Diffs can be far larger than a status listing, and a slow disk or a huge
#: working tree should not abort a checkpoint.
_DIFF_TIMEOUT_SECONDS = 120.0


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

    async def head_commit(self, cwd: Path) -> str | None:
        result = await self._git(["rev-parse", "HEAD"], cwd=cwd)
        if not result.succeeded:
            # Unborn branch: the repository exists but has no commit yet.
            return None
        return result.first_stdout_line() or None

    async def current_branch(self, cwd: Path) -> str | None:
        result = await self._git(["branch", "--show-current"], cwd=cwd)
        if not result.succeeded:
            return None
        # Empty output means a detached HEAD, which is a valid state, not a failure.
        return result.first_stdout_line() or None

    async def status_changes(self, cwd: Path) -> tuple[GitFileChange, ...]:
        result = await self._git(["status", "--porcelain=v1", "-z"], cwd=cwd)
        if not result.succeeded:
            raise CheckpointError(
                f"Could not read the working tree state of {cwd}: "
                f"'git status' {_describe_failure(result)}"
            )
        return parse_porcelain_z(result.stdout)

    async def diff(self, cwd: Path, *, staged: bool) -> bytes:
        arguments = ["diff", "--binary"]
        if staged:
            arguments.insert(1, "--cached")

        result = await self._runner.run(
            ProcessRequest(
                command=[self._executable, *arguments],
                cwd=cwd,
                timeout_seconds=_DIFF_TIMEOUT_SECONDS,
                binary_output=True,
            )
        )
        if not result.succeeded:
            kind = "staged" if staged else "working tree"
            raise CheckpointError(
                f"Could not capture the {kind} diff of {cwd}: "
                f"'git {' '.join(arguments)}' {_describe_failure(result)}"
            )
        return result.stdout_bytes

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


def _describe_failure(result: ProcessResult) -> str:
    """Turn a failed git run into a sentence a user can act on."""
    if result.outcome is ProcessOutcome.NOT_FOUND:
        return "could not be run: git is not on PATH"
    if result.outcome is ProcessOutcome.TIMED_OUT:
        return f"timed out ({result.detail})"
    if result.outcome is ProcessOutcome.FAILED_TO_START:
        return f"could not be started ({result.detail})"
    detail = result.first_stderr_line() or "no output"
    return f"exited with {result.exit_code}: {detail}"


def parse_porcelain_z(payload: str) -> tuple[GitFileChange, ...]:
    """Parse ``git status --porcelain=v1 -z`` output.

    The ``-z`` form is used rather than the default because git otherwise quotes
    and escapes any path containing a space or a non-ASCII byte, which would
    have to be un-escaped again to be usable. With NUL separators the paths
    arrive verbatim.

    Each record is ``XY<space>PATH``. Renames and copies are followed by a
    second record holding the original path, which is why this cannot be a
    simple split.
    """
    if not payload:
        return ()

    fields = payload.split("\0")
    changes: list[GitFileChange] = []
    index = 0

    while index < len(fields):
        record = fields[index]
        index += 1
        if not record:
            continue

        if len(record) < 4:
            msg = (
                f"unexpected 'git status --porcelain=v1 -z' record {record!r}: "
                f"expected two status characters, a space and a path"
            )
            raise CheckpointError(msg)

        index_status, worktree_status, path = record[0], record[1], record[3:]

        original_path: str | None = None
        if index_status in _RENAME_LIKE or worktree_status in _RENAME_LIKE:
            if index >= len(fields):
                msg = f"rename record {record!r} is missing its original path"
                raise CheckpointError(msg)
            original_path = fields[index]
            index += 1

        changes.append(
            GitFileChange(
                path=path,
                index_status=index_status,
                worktree_status=worktree_status,
                original_path=original_path,
            )
        )

    return tuple(changes)
