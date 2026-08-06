"""Read-only use cases: listing, showing and reading the log."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from flowmarshal.application.dependencies import TaskServices
from flowmarshal.application.rebuild_state import diff_states
from flowmarshal.domain.checkpoints import CheckpointManifest
from flowmarshal.domain.events import EventType, TaskEvent
from flowmarshal.domain.tasks import TaskSpec, TaskState, TaskStatus
from flowmarshal.errors import FlowMarshalError
from flowmarshal.storage.layout import TaskPaths

__all__ = [
    "ListTasksService",
    "ReadEventsService",
    "ShowTaskService",
    "TaskSummary",
    "TaskView",
]

logger = logging.getLogger(__name__)

#: How many recent events ``task show`` displays without being asked.
DEFAULT_EVENT_TAIL = 10


@dataclass(frozen=True, slots=True)
class TaskSummary:
    """One row of ``flowmarshal task list``.

    ``error`` is set when the task could not be read. A broken task is still
    listed: hiding it would make it invisible exactly when it needs attention.
    """

    task_id: str
    title: str = ""
    status: TaskStatus | None = None
    repository_root: str = ""
    created_at: datetime | None = None
    assignment_count: int = 0
    last_event_type: EventType | None = None
    last_event_at: datetime | None = None
    error: str | None = None

    @property
    def is_broken(self) -> bool:
        """True when this task could not be read."""
        return self.error is not None


@dataclass(frozen=True, slots=True)
class TaskView:
    """Everything ``flowmarshal task show`` and ``status`` render."""

    spec: TaskSpec
    state: TaskState
    events: tuple[TaskEvent, ...]
    recent_events: tuple[TaskEvent, ...]
    latest_checkpoint: CheckpointManifest | None
    paths: TaskPaths
    cache_differences: tuple[str, ...]

    @property
    def cache_is_stale(self) -> bool:
        """True when ``state.yaml`` disagrees with the event log."""
        return bool(self.cache_differences)


class ListTasksService:
    """Summarises every stored task."""

    __slots__ = ("_services",)

    def __init__(self, services: TaskServices) -> None:
        self._services = services

    async def execute(self) -> tuple[TaskSummary, ...]:
        """Return one summary per task, newest id last.

        Never raises for a single broken task: it is reported in that row's
        ``error`` and the rest of the list is still produced.
        """
        summaries: list[TaskSummary] = []
        for task_id in self._services.repository.task_ids():
            summaries.append(await self._summarise(task_id))
        return tuple(summaries)

    async def _summarise(self, task_id: str) -> TaskSummary:
        try:
            spec = await self._services.repository.load_spec(task_id)
            events = await self._services.read_events(task_id)
            state = self._services.projector.project(events)
        except FlowMarshalError as exc:
            logger.warning("Task %s could not be read", task_id, exc_info=True)
            return TaskSummary(task_id=task_id, error=str(exc))

        last = events[-1] if events else None
        return TaskSummary(
            task_id=task_id,
            title=spec.title,
            status=state.status,
            repository_root=str(spec.repository.root),
            created_at=spec.created_at,
            assignment_count=len(state.assignments),
            last_event_type=last.event_type if last else None,
            last_event_at=last.occurred_at if last else None,
        )


class ShowTaskService:
    """Assembles the full picture of one task."""

    __slots__ = ("_services",)

    def __init__(self, services: TaskServices) -> None:
        self._services = services

    async def execute(self, task_id: str, *, tail: int = DEFAULT_EVENT_TAIL) -> TaskView:
        """Load contract, events, projection and the latest checkpoint.

        Raises:
            TaskNotFoundError: The task does not exist.
            CorruptEventLogError: The event log cannot be read.
        """
        services = self._services
        spec = await services.repository.load_spec(task_id)
        events = await services.read_events(task_id)
        state = services.projector.project(events)

        cached = await self._safe_cached_state(task_id)
        differences = diff_states(cached, state)

        latest = state.latest_checkpoint
        manifest: CheckpointManifest | None = None
        if latest is not None:
            manifest = await self._safe_manifest(task_id, latest.checkpoint_id)

        return TaskView(
            spec=spec,
            state=state,
            events=events,
            recent_events=events[-tail:] if tail > 0 else events,
            latest_checkpoint=manifest,
            paths=services.repository.paths(task_id),
            cache_differences=differences,
        )

    async def _safe_cached_state(self, task_id: str) -> TaskState | None:
        try:
            return await self._services.repository.load_state(task_id)
        except FlowMarshalError:
            logger.warning("Cached state for %s is unreadable", task_id, exc_info=True)
            return None

    async def _safe_manifest(self, task_id: str, checkpoint_id: str) -> CheckpointManifest | None:
        try:
            return await self._services.checkpoints.load(task_id, checkpoint_id)
        except FlowMarshalError:
            logger.warning(
                "Checkpoint %s of task %s could not be read", checkpoint_id, task_id, exc_info=True
            )
            return None


class ReadEventsService:
    """Reads and filters the canonical log for ``flowmarshal logs``."""

    __slots__ = ("_services",)

    def __init__(self, services: TaskServices) -> None:
        self._services = services

    async def execute(
        self,
        task_id: str,
        *,
        limit: int | None = None,
        event_type: EventType | None = None,
        agent_id: str | None = None,
    ) -> tuple[TaskEvent, ...]:
        """Return matching events, oldest first.

        ``limit`` keeps the *most recent* matches, which is what someone
        watching a task actually wants.

        Raises:
            TaskNotFoundError: The task does not exist.
            CorruptEventLogError: The log cannot be read.
        """
        services = self._services
        await services.repository.load_spec(task_id)
        events = await services.read_events(task_id)

        if event_type is not None:
            events = tuple(item for item in events if item.event_type is event_type)
        if agent_id is not None:
            events = tuple(item for item in events if item.agent_id == agent_id)
        if limit is not None and limit > 0:
            events = events[-limit:]
        return events
