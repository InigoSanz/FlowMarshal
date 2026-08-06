"""Time handling.

Every timestamp FlowMarshal persists is timezone-aware UTC, serialised with a
trailing ``Z``. The clock is an injected dependency so tests can pin it instead
of tolerating whatever ``datetime.now()`` returns.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import UTC, datetime, timedelta
from typing import Annotated

from pydantic import AfterValidator, PlainSerializer

__all__ = ["Clock", "FixedClock", "SystemClock", "UtcDatetime", "to_iso_z"]


def to_iso_z(moment: datetime) -> str:
    """Render an aware datetime as ISO-8601 UTC with a ``Z`` suffix."""
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _require_aware_utc(value: datetime) -> datetime:
    """Reject naive datetimes and normalise everything else to UTC.

    A naive timestamp in an event log is unreadable a month later: nobody
    remembers which machine wrote it or what its offset was.
    """
    if value.tzinfo is None:
        msg = "datetime must be timezone-aware (UTC); naive values are rejected"
        raise ValueError(msg)
    return value.astimezone(UTC)


#: Aware-UTC datetime that serialises to ``2026-08-06T11:00:00Z`` in JSON/YAML.
UtcDatetime = Annotated[
    datetime,
    AfterValidator(_require_aware_utc),
    PlainSerializer(to_iso_z, return_type=str, when_used="json"),
]


class Clock(ABC):
    """Source of the current time."""

    __slots__ = ()

    @abstractmethod
    def now(self) -> datetime:
        """Return the current instant as an aware UTC datetime."""


class SystemClock(Clock):
    """The real wall clock."""

    __slots__ = ()

    def now(self) -> datetime:
        return datetime.now(UTC)


class FixedClock(Clock):
    """A clock that only moves when told to.

    Used by the test suite so event timestamps and generated task ids are
    reproducible rather than merely plausible.
    """

    __slots__ = ("_current", "_step")

    def __init__(self, start: datetime, *, step: timedelta = timedelta(seconds=1)) -> None:
        """
        Args:
            start: First instant returned by :meth:`now`.
            step: How far the clock advances after each call. ``timedelta(0)``
                freezes it entirely.
        """
        self._current = _require_aware_utc(start)
        self._step = step

    def now(self) -> datetime:
        current = self._current
        self._current = current + self._step
        return current

    def peek(self) -> datetime:
        """Current instant without advancing the clock."""
        return self._current
