"""Per-key async locks.

Used to serialise appends to one task's event log and to serialise workspace
preparation for one task. Keyed rather than global on purpose: two tasks must
never wait on each other, and from phase 5 several agents will be working at
once.

The guarantee is **within a single FlowMarshal process**. Two FlowMarshal
processes acting on the same task can still interleave; that limitation is
declared in ADR-0006 rather than papered over.
"""

from __future__ import annotations

from asyncio import Lock

__all__ = ["KeyedLocks"]


class KeyedLocks:
    """A lazily created :class:`asyncio.Lock` per key."""

    __slots__ = ("_locks",)

    def __init__(self) -> None:
        self._locks: dict[str, Lock] = {}

    def get(self, key: str) -> Lock:
        """Return the lock for ``key``, creating it on first use.

        Safe without a lock of its own: there is no ``await`` between the lookup
        and the insertion, so the event loop cannot interleave another coroutine
        in between.
        """
        lock = self._locks.get(key)
        if lock is None:
            lock = Lock()
            self._locks[key] = lock
        return lock

    def __len__(self) -> int:
        return len(self._locks)

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and key in self._locks
