"""Use case: rebuild ``state.yaml`` from the event log.

The projection is a cache. This is the command that proves it: it reprojects
from ``events.jsonl`` and replaces the file atomically, or - with ``--check`` -
reports the drift without touching anything.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from flowmarshal.application.dependencies import TaskServices
from flowmarshal.domain.tasks import TaskState

__all__ = ["RebuildOutcome", "RebuildTaskStateService", "diff_states"]

logger = logging.getLogger(__name__)

#: More than this and the report becomes noise; the full state is on disk.
MAX_REPORTED_DIFFERENCES = 20


@dataclass(frozen=True, slots=True)
class RebuildOutcome:
    """What the rebuild found, and whether it wrote anything."""

    task_id: str
    cached: TaskState | None
    projected: TaskState
    differences: tuple[str, ...]
    written: bool

    @property
    def cache_missing(self) -> bool:
        """True when there was no ``state.yaml`` at all."""
        return self.cached is None

    @property
    def matches(self) -> bool:
        """True when the cache already agreed with the event log."""
        return self.cached is not None and not self.differences


class RebuildTaskStateService:
    """Reprojects a task and, unless checking only, replaces its cache."""

    __slots__ = ("_services",)

    def __init__(self, services: TaskServices) -> None:
        self._services = services

    async def execute(self, task_id: str, *, check_only: bool = False) -> RebuildOutcome:
        """Rebuild or verify the cached projection.

        Args:
            task_id: Task to reproject.
            check_only: Report differences without writing.

        Raises:
            TaskNotFoundError: The task does not exist.
            CorruptEventLogError: The log cannot be read.
            ProjectionError: The log describes an impossible history.
        """
        services = self._services

        # Fails loudly rather than silently rebuilding a task that is not there.
        await services.repository.load_spec(task_id)

        projected = await services.project(task_id)
        cached = await self._load_cached(task_id)
        differences = diff_states(cached, projected)

        written = False
        if not check_only and (cached is None or differences):
            await services.repository.save_state(projected)
            written = True
            logger.debug("Rebuilt state.yaml for %s", task_id)

        return RebuildOutcome(
            task_id=task_id,
            cached=cached,
            projected=projected,
            differences=differences,
            written=written,
        )

    async def _load_cached(self, task_id: str) -> TaskState | None:
        """Read the cache, treating an unreadable one as absent.

        A corrupt cache is exactly what this command exists to fix, so it must
        not be the reason the command cannot run.
        """
        try:
            return await self._services.repository.load_state(task_id)
        except Exception:
            logger.warning(
                "Cached state for %s is unreadable; treating it as missing", task_id, exc_info=True
            )
            return None


def diff_states(cached: TaskState | None, projected: TaskState) -> tuple[str, ...]:
    """Describe how a cached projection differs from a freshly computed one."""
    if cached is None:
        return ("state.yaml is missing",)

    differences: list[str] = []
    _walk(cached.model_dump(mode="json"), projected.model_dump(mode="json"), "", differences)
    if len(differences) > MAX_REPORTED_DIFFERENCES:
        remaining = len(differences) - MAX_REPORTED_DIFFERENCES
        return (*differences[:MAX_REPORTED_DIFFERENCES], f"... and {remaining} more difference(s)")
    return tuple(differences)


def _walk(cached: Any, projected: Any, path: str, out: list[str]) -> None:
    if isinstance(cached, Mapping) and isinstance(projected, Mapping):
        for key in sorted(set(cached) | set(projected)):
            child = f"{path}.{key}" if path else str(key)
            if key not in cached:
                out.append(f"{child}: missing from state.yaml, projected {projected[key]!r}")
            elif key not in projected:
                out.append(f"{child}: {cached[key]!r} in state.yaml, absent from the event log")
            else:
                _walk(cached[key], projected[key], child, out)
        return

    if isinstance(cached, list) and isinstance(projected, list):
        if len(cached) != len(projected):
            out.append(f"{path}: {len(cached)} item(s) in state.yaml, {len(projected)} projected")
            return
        for index, (left, right) in enumerate(zip(cached, projected, strict=True)):
            _walk(left, right, f"{path}[{index}]", out)
        return

    if cached != projected:
        out.append(f"{path or '<root>'}: {cached!r} in state.yaml, {projected!r} projected")
