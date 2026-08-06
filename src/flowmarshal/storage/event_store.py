"""Append-only event log (ADR-0006).

``events.jsonl`` is the canonical history of a task. One compact JSON object per
UTF-8 line, sequences starting at 1 with no gaps and no duplicates.

Concurrency
-----------
Writes are serialised by an :class:`asyncio.Lock` **per task**, so two tasks
never wait on each other. The sequence number is chosen inside that lock, which
is what guarantees it is unique and contiguous.

This protects concurrent coroutines **inside a single FlowMarshal process** and
nothing more. Two FlowMarshal processes appending to the same task at the same
time can still interleave and corrupt the log. Phase 2 does not need
cross-process safety - every command is a short-lived invocation - and the
detection built into :meth:`JsonlEventStore.read` will surface the damage rather
than hide it. See ADR-0006 for the planned remedy.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from abc import ABC, abstractmethod
from asyncio import Lock
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from flowmarshal.domain.events import (
    EVENT_SCHEMA_VERSION,
    TASK_EVENT_ADAPTER,
    EventBuilder,
    TaskEvent,
)
from flowmarshal.errors import (
    CorruptEventLogError,
    EventSequenceError,
    EventTaskMismatchError,
    EventTooLargeError,
    UnsupportedEventSchemaError,
)
from flowmarshal.storage.layout import StorageLayout

__all__ = ["DEFAULT_MAX_EVENT_BYTES", "EventStore", "JsonlEventStore"]

logger = logging.getLogger(__name__)

#: Per-event ceiling. Comfortably above any legitimate event and far below the
#: size at which a single line makes the log painful to read or repair.
DEFAULT_MAX_EVENT_BYTES = 64 * 1024


class EventStore(ABC):
    """Append-only storage for task events."""

    __slots__ = ()

    @abstractmethod
    async def append(self, task_id: str, builder: EventBuilder) -> TaskEvent:
        """Append one event and return it, sequence included.

        ``builder`` receives the sequence number the store assigned. Callers
        cannot choose it: only the store knows what comes next, and only while
        holding that task's lock.

        Raises:
            EventTooLargeError: The serialised event exceeds the size limit.
            EventLogError: The log could not be read to determine the sequence.
        """

    @abstractmethod
    async def read(self, task_id: str) -> tuple[TaskEvent, ...]:
        """Return every event for ``task_id``, in order.

        Raises:
            CorruptEventLogError: A line is unparseable or fails validation.
            EventSequenceError: Sequences are duplicated, missing or unordered.
            EventTaskMismatchError: A line belongs to a different task.
            UnsupportedEventSchemaError: A line declares an unknown schema.
        """

    @abstractmethod
    async def last_sequence(self, task_id: str) -> int:
        """Highest sequence written for ``task_id``; ``0`` when empty."""


class JsonlEventStore(EventStore):
    """JSON Lines implementation with one lock per task."""

    __slots__ = ("_last_sequence", "_layout", "_locks", "_max_event_bytes")

    def __init__(
        self,
        layout: StorageLayout,
        *,
        max_event_bytes: int = DEFAULT_MAX_EVENT_BYTES,
    ) -> None:
        """
        Args:
            layout: Resolves the path of each task's log.
            max_event_bytes: Ceiling for one serialised event line.
        """
        self._layout = layout
        self._max_event_bytes = max_event_bytes
        self._locks: dict[str, Lock] = {}
        self._last_sequence: dict[str, int] = {}

    def _lock_for(self, task_id: str) -> Lock:
        """Return this task's lock, creating it on first use.

        Safe without a lock of its own: there is no ``await`` between the lookup
        and the insertion, so the event loop cannot interleave another coroutine
        in between.
        """
        lock = self._locks.get(task_id)
        if lock is None:
            lock = Lock()
            self._locks[task_id] = lock
        return lock

    async def append(self, task_id: str, builder: EventBuilder) -> TaskEvent:
        path = self._layout.task(task_id).events_file

        async with self._lock_for(task_id):
            previous = self._last_sequence.get(task_id)
            if previous is None:
                previous = await asyncio.to_thread(_scan_last_sequence, path, task_id)

            event = builder(previous + 1)
            _reject_inconsistent_event(event, task_id=task_id, expected_sequence=previous + 1)

            line = event.model_dump_json() + "\n"
            data = line.encode("utf-8")
            if len(data) > self._max_event_bytes:
                raise EventTooLargeError(task_id, len(data), self._max_event_bytes)

            # Off the event loop: fsync blocks, and another task's append must
            # not wait on this one. That is the whole point of a per-task lock.
            await asyncio.to_thread(_append_line, path, data)
            self._last_sequence[task_id] = event.sequence
            logger.debug("Appended %s #%s to %s", event.event_type, event.sequence, path)
            return event

    async def read(self, task_id: str) -> tuple[TaskEvent, ...]:
        path = self._layout.task(task_id).events_file
        return await asyncio.to_thread(read_event_log, path, task_id)

    async def last_sequence(self, task_id: str) -> int:
        cached = self._last_sequence.get(task_id)
        if cached is not None:
            return cached
        path = self._layout.task(task_id).events_file
        return await asyncio.to_thread(_scan_last_sequence, path, task_id)


def _append_line(path: Path, data: bytes) -> None:
    """Append one line and make it durable before returning."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _reject_inconsistent_event(event: TaskEvent, *, task_id: str, expected_sequence: int) -> None:
    """Guard against a builder that ignored the sequence or the task id."""
    if event.task_id != task_id:
        msg = f"event builder produced task_id {event.task_id!r}, expected {task_id!r}"
        raise ValueError(msg)
    if event.sequence != expected_sequence:
        msg = f"event builder produced sequence {event.sequence}, expected {expected_sequence}"
        raise ValueError(msg)


def _scan_last_sequence(path: Path, task_id: str) -> int:
    """Read the log to find the highest sequence already written."""
    events = read_event_log(path, task_id)
    return events[-1].sequence if events else 0


def read_event_log(path: Path, task_id: str) -> tuple[TaskEvent, ...]:
    """Parse and validate an entire event log.

    Every failure names the exact line. Nothing is skipped: an event that cannot
    be understood is a hole in the canonical history, and pretending otherwise
    would produce a projection that silently disagrees with reality.
    """
    if not path.is_file():
        return ()

    raw = path.read_bytes()
    if not raw:
        return ()

    if not raw.endswith(b"\n"):
        raise CorruptEventLogError(
            path,
            raw.count(b"\n") + 1,
            "the file does not end with a newline, so its last event is truncated",
        )

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CorruptEventLogError(path, 1, f"the file is not valid UTF-8: {exc}") from exc

    events: list[TaskEvent] = []
    expected = 1

    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            raise CorruptEventLogError(path, line_number, "blank line in an append-only log")

        event = _parse_line(path, line_number, line)

        if event.task_id != task_id:
            raise EventTaskMismatchError(path, line_number, task_id, event.task_id)
        if event.sequence != expected:
            raise EventSequenceError(path, line_number, expected, event.sequence)

        events.append(event)
        expected += 1

    return tuple(events)


def _parse_line(path: Path, line_number: int, line: str) -> TaskEvent:
    try:
        decoded: Any = json.loads(line)
    except json.JSONDecodeError as exc:
        raise CorruptEventLogError(path, line_number, f"not valid JSON: {exc}") from exc

    if not isinstance(decoded, dict):
        raise CorruptEventLogError(
            path, line_number, f"expected a JSON object, found {type(decoded).__name__}"
        )

    # Checked before full validation so an unknown schema is reported as such
    # rather than as a pile of unrelated field errors.
    schema_version = decoded.get("schema_version")
    if schema_version != EVENT_SCHEMA_VERSION:
        raise UnsupportedEventSchemaError(path, line_number, schema_version, EVENT_SCHEMA_VERSION)

    try:
        return TASK_EVENT_ADAPTER.validate_python(decoded)
    except ValidationError as exc:
        logger.debug("Event validation failed at %s:%s", path, line_number, exc_info=True)
        raise CorruptEventLogError(path, line_number, _summarise(exc)) from exc


def _summarise(exc: ValidationError) -> str:
    parts: list[str] = []
    for error in exc.errors()[:5]:
        location = ".".join(str(item) for item in error["loc"]) or "<root>"
        parts.append(f"{location}: {error['msg']}")
    return "; ".join(parts)
