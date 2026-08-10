"""One writer per task, enforced across processes.

Phase 2 guaranteed a single *writer within one process*: an ``asyncio.Lock`` per
task, honestly documented as not protecting against a second FlowMarshal
(ADR-0006). That was defensible while every command finished in a second.

``flowmarshal run`` changes it. It holds a task open for as long as the agents
work - minutes, sometimes longer - and during that time the user will
legitimately open another terminal to look at ``status`` or ``logs``. Readers are
fine. A second *writer* is not: two processes appending to the same event log
would interleave sequence numbers and corrupt the history (ADR-0015).

**The operating system's lock is the authority, not the file.** A leftover
``task.lock`` from a crashed process means nothing: the OS released its lock
when the process died, so the next writer acquires it immediately. The file's
contents are advisory metadata, useful only for telling the user *who* holds it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import IO, Self

import yaml

from flowmarshal.domain.clock import Clock
from flowmarshal.errors import TaskLeaseError, TaskLeaseHeldError
from flowmarshal.storage.layout import StorageLayout

__all__ = ["FileTaskLeaseManager", "LeaseHolder", "TaskLease", "TaskLeaseManager"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class LeaseHolder:
    """Advisory metadata about whoever holds a lease."""

    process_id: int
    command: str
    started_at: str
    host: str = ""

    def describe(self) -> str:
        """One line naming the holder, for an error message."""
        return f"FlowMarshal process {self.process_id} ({self.command}, started {self.started_at})"


class TaskLease:
    """A held lease. Released on exit, whatever happens."""

    __slots__ = ("_handle", "_path", "_released")

    def __init__(self, path: Path, handle: IO[str]) -> None:
        self._path = path
        self._handle = handle
        self._released = False

    @property
    def path(self) -> Path:
        """The lock file backing this lease."""
        return self._path

    def release(self) -> None:
        """Release the OS lock and close the file.

        The file itself is left behind on purpose: deleting it would race with
        another process that has just opened it, and an unlocked file is
        harmless.
        """
        if self._released:
            return
        self._released = True
        with contextlib.suppress(OSError, ValueError):
            _unlock(self._handle)
        with contextlib.suppress(OSError, ValueError):
            self._handle.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.release()


class TaskLeaseManager:
    """Acquires the single-writer lease for a task."""

    __slots__ = ()

    def acquire(self, task_id: str, *, command: str) -> TaskLease:
        """Take the lease, or fail saying who has it.

        Raises:
            TaskLeaseHeldError: Another process is mutating this task.
            TaskLeaseError: The lock file itself could not be used.
        """
        raise NotImplementedError

    def holder(self, task_id: str) -> LeaseHolder | None:
        """Whoever the lock file claims holds the lease, if anyone."""
        raise NotImplementedError

    @contextlib.asynccontextmanager
    async def hold(self, task_id: str, *, command: str) -> AsyncIterator[TaskLease]:
        """Hold the lease for the duration of an async block."""
        lease = await asyncio.to_thread(self.acquire, task_id, command=command)
        try:
            yield lease
        finally:
            await asyncio.to_thread(lease.release)


class FileTaskLeaseManager(TaskLeaseManager):
    """Lease backed by an exclusive OS lock on ``<task>/task.lock``.

    ``msvcrt.locking`` on Windows, ``fcntl.flock`` elsewhere, behind one
    interface. Both are released by the kernel when the holding process exits,
    which is exactly the property a crash-safe lease needs.
    """

    __slots__ = ("_clock", "_layout")

    def __init__(self, layout: StorageLayout, clock: Clock) -> None:
        self._layout = layout
        self._clock = clock

    def acquire(self, task_id: str, *, command: str) -> TaskLease:
        path = self._layout.task(task_id).lease_file
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handle = path.open("a+", encoding="utf-8")
        except OSError as exc:
            raise TaskLeaseError(f"Could not open the task lease file {path}: {exc}") from exc

        try:
            _lock(handle)
        except BlockingIOError:
            handle.close()
            holder = self.holder(task_id)
            raise TaskLeaseHeldError(
                task_id, holder.describe() if holder else "another FlowMarshal process"
            ) from None
        except OSError as exc:
            handle.close()
            raise TaskLeaseError(f"Could not lock {path}: {exc}") from exc

        self._write_metadata(handle, command)
        logger.debug("Acquired the task lease for %s", task_id)
        return TaskLease(path, handle)

    def holder(self, task_id: str) -> LeaseHolder | None:
        path = self._layout.task(task_id).lease_file
        if not path.is_file():
            return None
        try:
            payload = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            # Including PermissionError: knowing *who* holds the lease is a
            # convenience, and failing to read it must never break a command.
            return None
        if not isinstance(payload, dict):
            return None

        try:
            return LeaseHolder(
                process_id=int(payload.get("pid", 0)),
                command=str(payload.get("command", "unknown")),
                started_at=str(payload.get("started_at", "unknown")),
                host=str(payload.get("host", "")),
            )
        except (TypeError, ValueError):
            return None

    def _write_metadata(self, handle: IO[str], command: str) -> None:
        """Record who holds the lease. Advisory only; never a lock in itself."""
        payload = {
            "pid": os.getpid(),
            "command": command,
            "started_at": self._clock.now().isoformat(),
        }
        with contextlib.suppress(OSError, ValueError):
            handle.seek(0)
            handle.truncate()
            handle.write(yaml.safe_dump(payload, sort_keys=True))
            handle.flush()


#: Byte the Windows lock is taken on, far past any metadata the file holds.
#:
#: ``msvcrt.locking`` locks a *region*, and a locked region cannot even be read
#: by another process. Locking byte 0 would therefore make the holder's own
#: metadata unreadable - and telling the user who holds the lease is half the
#: reason the file exists. Locking a byte beyond the content leaves the metadata
#: readable while the lock stays exclusive.
_LOCK_OFFSET = 1 << 30


if sys.platform == "win32":  # pragma: no cover - selected by platform
    import msvcrt

    def _lock(handle: IO[str]) -> None:
        """Take an exclusive, non-blocking lock on a byte past the metadata."""
        handle.seek(_LOCK_OFFSET)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            # Windows reports contention as EACCES/EDEADLOCK rather than
            # EWOULDBLOCK; both mean "somebody else has it".
            raise BlockingIOError(str(exc)) from exc
        finally:
            handle.seek(0)

    def _unlock(handle: IO[str]) -> None:
        handle.seek(_LOCK_OFFSET)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            handle.seek(0)

else:  # pragma: no cover - selected by platform
    import fcntl

    def _lock(handle: IO[str]) -> None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(handle: IO[str]) -> None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
