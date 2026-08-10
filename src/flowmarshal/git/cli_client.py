"""Git access through the real ``git`` command (ADR-0002).

Every call is an argument list executed by a :class:`ProcessRunner`, so this
module launches nothing itself and is fully testable with
:class:`~flowmarshal.processes.fake.FakeProcessRunner`.
"""

from __future__ import annotations

import logging
from pathlib import Path

from flowmarshal.domain.git import (
    GitClient,
    GitFileChange,
    GitRepositoryInfo,
    GitWorktree,
    GitWorktreeRemovalResult,
)
from flowmarshal.domain.process import ProcessOutcome, ProcessRequest, ProcessResult, ProcessRunner
from flowmarshal.errors import CheckpointError, GitCommandError

__all__ = ["GitCliClient", "parse_porcelain_z", "parse_worktree_porcelain"]

logger = logging.getLogger(__name__)

#: ``git rev-parse --abbrev-ref HEAD`` reports this literal when HEAD is detached.
_DETACHED_HEAD = "HEAD"

#: Status letters that carry a second, original path in ``-z`` output.
_RENAME_LIKE = frozenset({"R", "C"})

#: Diffs can be far larger than a status listing, and a slow disk or a huge
#: working tree should not abort a checkpoint.
_DIFF_TIMEOUT_SECONDS = 120.0

#: Creating a worktree copies a whole checkout; on a large repository or a
#: network share that is far slower than a status query.
_WORKTREE_TIMEOUT_SECONDS = 300.0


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

    async def list_tracked_files(self, cwd: Path) -> tuple[str, ...]:
        result = await self._git(["ls-files", "-z"], cwd=cwd)
        if not result.succeeded:
            raise GitCommandError("ls-files -z", _describe_failure(result), cwd=cwd)
        # -z means no quoting, so paths with spaces or accents arrive verbatim.
        return tuple(entry for entry in result.stdout.split("\0") if entry)

    async def commits_since(self, cwd: Path, base_commit: str) -> tuple[str, ...]:
        result = await self._git(
            ["log", "--format=%h %s", f"{base_commit}..HEAD"],
            cwd=cwd,
        )
        if not result.succeeded:
            # An unknown base or an unborn branch is not worth failing a whole
            # execution over: the caller only wants to know about surprises.
            logger.debug("Could not list commits since %s in %s", base_commit, cwd)
            return ()
        return tuple(line.strip() for line in result.stdout.splitlines() if line.strip())

    # -- refs -------------------------------------------------------------- #

    async def is_valid_branch_name(self, name: str) -> bool:
        if not name or name != name.strip():
            return False
        result = await self._git(["check-ref-format", "--branch", name])
        return result.succeeded

    async def resolve_commit(self, cwd: Path, revision: str) -> str | None:
        # ^{commit} makes git refuse a tag or tree that merely resolves.
        result = await self._git(
            ["rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}"], cwd=cwd
        )
        if not result.succeeded:
            return None
        return result.first_stdout_line() or None

    async def branch_exists(self, cwd: Path, branch: str) -> bool:
        result = await self._git(
            ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], cwd=cwd
        )
        return result.succeeded

    async def delete_branch(self, cwd: Path, branch: str) -> None:
        # --delete, never --delete --force: git refuses to drop a branch whose
        # commits are not merged anywhere, and that refusal is a feature.
        result = await self._git(["branch", "--delete", branch], cwd=cwd)
        if not result.succeeded:
            raise GitCommandError(f"branch --delete {branch}", _describe_failure(result), cwd=cwd)

    # -- worktrees --------------------------------------------------------- #

    async def add_worktree(self, cwd: Path, *, path: Path, branch: str, base_commit: str) -> None:
        result = await self._git(
            ["worktree", "add", "-b", branch, str(path), base_commit],
            cwd=cwd,
            timeout_seconds=_WORKTREE_TIMEOUT_SECONDS,
        )
        if not result.succeeded:
            raise GitCommandError(
                f"worktree add -b {branch} <path> {base_commit[:12]}",
                _describe_failure(result),
                cwd=cwd,
            )

    async def list_worktrees(self, cwd: Path) -> tuple[GitWorktree, ...]:
        result = await self._git(["worktree", "list", "--porcelain", "-z"], cwd=cwd)
        if not result.succeeded:
            # -z arrived in git 2.36. Older builds still speak plain porcelain.
            logger.debug("'worktree list -z' failed; retrying without it")
            result = await self._git(["worktree", "list", "--porcelain"], cwd=cwd)
            if not result.succeeded:
                raise GitCommandError(
                    "worktree list --porcelain", _describe_failure(result), cwd=cwd
                )
        return parse_worktree_porcelain(result.stdout)

    async def remove_worktree(
        self, cwd: Path, path: Path, *, force: bool = False
    ) -> GitWorktreeRemovalResult:
        arguments = ["worktree", "remove"]
        if force:
            arguments.append("--force")
        arguments.append(str(path))

        result = await self._git(arguments, cwd=cwd, timeout_seconds=_WORKTREE_TIMEOUT_SECONDS)
        if not result.succeeded:
            raise GitCommandError(
                f"worktree remove{' --force' if force else ''} <path>",
                _describe_failure(result),
                cwd=cwd,
            )
        return GitWorktreeRemovalResult(
            path=path,
            removed=True,
            forced=force,
            detail=result.first_stdout_line() or result.first_stderr_line(),
        )

    async def prune_worktrees(self, cwd: Path) -> int:
        result = await self._git(["worktree", "prune", "--verbose"], cwd=cwd)
        if not result.succeeded:
            raise GitCommandError("worktree prune", _describe_failure(result), cwd=cwd)
        return sum(1 for line in result.stdout.splitlines() if line.strip())

    async def _git(
        self,
        arguments: list[str],
        *,
        cwd: Path | None = None,
        timeout_seconds: float | None = None,
    ) -> ProcessResult:
        return await self._runner.run(
            ProcessRequest(
                command=[self._executable, *arguments],
                cwd=cwd,
                timeout_seconds=timeout_seconds or self._timeout_seconds,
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


def parse_worktree_porcelain(payload: str) -> tuple[GitWorktree, ...]:
    """Parse ``git worktree list --porcelain``, with or without ``-z``.

    Both forms emit the same attribute lines; ``-z`` terminates each with a NUL
    instead of a newline and separates records with an extra NUL. Handling both
    means an older git still works, and the human-readable listing is never
    parsed at all - its columns are aligned for reading, not for machines.

    A record looks like::

        worktree /path/to/checkout
        HEAD 716e9d2...
        branch refs/heads/main

    ``bare``, ``detached``, ``locked`` and ``prunable`` appear as bare flags.
    """
    if not payload.strip("\0 \r\n\t"):
        return ()

    separator = "\0" if "\0" in payload else "\n"
    worktrees: list[GitWorktree] = []
    current: dict[str, str | bool] = {}

    def flush() -> None:
        if current:
            worktrees.append(_build_worktree(current))
            current.clear()

    for raw in payload.split(separator):
        line = raw.strip("\r\n")
        if not line:
            # Blank attribute means end of record in both forms.
            flush()
            continue

        key, _, value = line.partition(" ")
        if key == "worktree":
            # A new record starts here even when the separator was swallowed.
            flush()
            current["worktree"] = value
        elif value:
            current[key] = value
        else:
            current[key] = True

    flush()
    return tuple(worktrees)


def _build_worktree(record: dict[str, str | bool]) -> GitWorktree:
    path = record.get("worktree")
    head = record.get("HEAD")
    branch = record.get("branch")

    return GitWorktree(
        path=Path(str(path)) if isinstance(path, str) else Path(),
        head=head if isinstance(head, str) else None,
        # git reports the full ref; the short name is what users and policy use.
        branch=str(branch).removeprefix("refs/heads/") if isinstance(branch, str) else None,
        is_bare=bool(record.get("bare", False)),
        is_detached=bool(record.get("detached", False)),
        is_locked="locked" in record,
        is_prunable="prunable" in record,
    )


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
