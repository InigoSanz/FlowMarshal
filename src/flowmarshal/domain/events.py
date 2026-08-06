"""The event log: FlowMarshal's canonical history.

``events.jsonl`` is the source of truth for a task's lifecycle; ``state.yaml``
is only a projection of it (ADR-0006). Nothing essential may live solely in the
projection.

Events form a Pydantic discriminated union on ``event_type``, so each event
carries exactly the payload its type defines. A malformed payload fails
validation at the boundary instead of surfacing as a ``KeyError`` inside the
projector.
"""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from flowmarshal.domain.assignments import AssignmentStatus
from flowmarshal.domain.clock import Clock, UtcDatetime
from flowmarshal.domain.ids import IdGenerator
from flowmarshal.domain.tasks import TaskStatus

__all__ = [
    "EVENT_SCHEMA_VERSION",
    "LOCAL_USER",
    "TASK_EVENT_ADAPTER",
    "ActorType",
    "AssignmentStartedEvent",
    "AssignmentStartedPayload",
    "CheckpointCreatedEvent",
    "CheckpointCreatedPayload",
    "EventActor",
    "EventBuilder",
    "EventType",
    "HandoffCompletedEvent",
    "HandoffCompletedPayload",
    "TaskCreatedEvent",
    "TaskCreatedPayload",
    "TaskEvent",
    "TaskEventFactory",
    "TaskStatusChangedEvent",
    "TaskStatusChangedPayload",
]

#: Readers reject any other value rather than guessing (see ADR-0006).
EVENT_SCHEMA_VERSION: Literal[1] = 1

#: Actor id used for locally invoked commands. Deliberately a constant rather
#: than the OS username: the log is evidence, not an audit trail of people, and
#: FlowMarshal does not collect personal data.
LOCAL_USER = "local-user"


class EventType(StrEnum):
    """Every kind of event the log can contain."""

    TASK_CREATED = "TASK_CREATED"
    TASK_STATUS_CHANGED = "TASK_STATUS_CHANGED"
    ASSIGNMENT_STARTED = "ASSIGNMENT_STARTED"
    CHECKPOINT_CREATED = "CHECKPOINT_CREATED"
    HANDOFF_COMPLETED = "HANDOFF_COMPLETED"


class ActorType(StrEnum):
    """Who caused an event."""

    USER = "USER"
    AGENT = "AGENT"
    SYSTEM = "SYSTEM"


class EventActor(BaseModel):
    """Origin of an event."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    type: ActorType
    id: str = Field(min_length=1)


# --------------------------------------------------------------------------- #
# Payloads
# --------------------------------------------------------------------------- #


class TaskCreatedPayload(BaseModel):
    """Enough of the contract to rebuild the projection without task.yaml."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str
    description: str | None = None
    repository_root: Path
    base_branch: str | None = None
    base_commit: str | None = None
    acceptance_criteria: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)


class TaskStatusChangedPayload(BaseModel):
    """An explicit task-level transition."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    previous: TaskStatus
    current: TaskStatus
    reason: str | None = None


class AssignmentStartedPayload(BaseModel):
    """A new assignment began running under some agent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    assignment_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    execution_id: str = Field(min_length=1)


class CheckpointCreatedPayload(BaseModel):
    """A checkpoint was written to disk.

    Carries a summary of the Git evidence so ``status`` and ``task list`` can
    render without opening every manifest.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    checkpoint_id: str = Field(min_length=1)
    assignment_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    branch: str | None = None
    head_commit: str | None = None
    is_dirty: bool = False
    changed_files: int = Field(default=0, ge=0)


class HandoffCompletedPayload(BaseModel):
    """A complete handoff, recorded as one event.

    Everything the projector needs to move both assignments consistently is
    here. Splitting this across several events would let a crash leave the
    projection with a source that is handed off to nothing.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_assignment_id: str = Field(min_length=1)
    source_agent_id: str = Field(min_length=1)
    source_final_status: AssignmentStatus
    target_assignment_id: str = Field(min_length=1)
    target_agent_id: str = Field(min_length=1)
    checkpoint_id: str = Field(min_length=1)
    reason: str | None = None


# --------------------------------------------------------------------------- #
# Events
# --------------------------------------------------------------------------- #


class TaskEventBase(BaseModel):
    """Fields shared by every event."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = EVENT_SCHEMA_VERSION
    sequence: int = Field(ge=1)
    """Monotonic per task, starting at 1, with no gaps."""

    event_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    occurred_at: UtcDatetime
    actor: EventActor

    @property
    def agent_id(self) -> str | None:
        """Agent this event concerns, when it concerns one."""
        return None


class TaskCreatedEvent(TaskEventBase):
    """The task contract was written. Always sequence 1."""

    event_type: Literal[EventType.TASK_CREATED] = EventType.TASK_CREATED
    payload: TaskCreatedPayload


class TaskStatusChangedEvent(TaskEventBase):
    """The task moved between lifecycle statuses."""

    event_type: Literal[EventType.TASK_STATUS_CHANGED] = EventType.TASK_STATUS_CHANGED
    payload: TaskStatusChangedPayload


class AssignmentStartedEvent(TaskEventBase):
    """An assignment started running."""

    event_type: Literal[EventType.ASSIGNMENT_STARTED] = EventType.ASSIGNMENT_STARTED
    payload: AssignmentStartedPayload

    @property
    def agent_id(self) -> str | None:
        return self.payload.agent_id


class CheckpointCreatedEvent(TaskEventBase):
    """A checkpoint was persisted."""

    event_type: Literal[EventType.CHECKPOINT_CREATED] = EventType.CHECKPOINT_CREATED
    payload: CheckpointCreatedPayload

    @property
    def agent_id(self) -> str | None:
        return self.payload.agent_id


class HandoffCompletedEvent(TaskEventBase):
    """Work moved from one assignment to a new one."""

    event_type: Literal[EventType.HANDOFF_COMPLETED] = EventType.HANDOFF_COMPLETED
    payload: HandoffCompletedPayload

    @property
    def agent_id(self) -> str | None:
        return self.payload.target_agent_id


#: Discriminated union of every event kind.
TaskEvent = Annotated[
    TaskCreatedEvent
    | TaskStatusChangedEvent
    | AssignmentStartedEvent
    | CheckpointCreatedEvent
    | HandoffCompletedEvent,
    Field(discriminator="event_type"),
]

#: Parses one JSON object into the right event class.
TASK_EVENT_ADAPTER: TypeAdapter[TaskEvent] = TypeAdapter(TaskEvent)

#: Builds an event once the store has assigned it a sequence number.
#:
#: The sequence cannot be chosen by the caller: only the store knows what comes
#: next, and only while holding that task's lock.
EventBuilder = Callable[[int], TaskEvent]


class TaskEventFactory:
    """Creates event builders with consistent ids, timestamps and actor.

    Pure domain: it needs a clock and an id generator, both of which are
    injected, so the events it produces are fully reproducible in tests.
    """

    __slots__ = ("_actor", "_clock", "_ids")

    def __init__(self, clock: Clock, ids: IdGenerator, *, actor: EventActor | None = None) -> None:
        self._clock = clock
        self._ids = ids
        self._actor = actor or EventActor(type=ActorType.USER, id=LOCAL_USER)

    @property
    def actor(self) -> EventActor:
        """Actor stamped on every event this factory builds."""
        return self._actor

    def task_created(self, task_id: str, payload: TaskCreatedPayload) -> EventBuilder:
        """Builder for :class:`TaskCreatedEvent`."""

        def build(sequence: int) -> TaskEvent:
            return TaskCreatedEvent(
                sequence=sequence,
                event_id=self._ids.new_event_id(),
                task_id=task_id,
                occurred_at=self._clock.now(),
                actor=self._actor,
                payload=payload,
            )

        return build

    def task_status_changed(self, task_id: str, payload: TaskStatusChangedPayload) -> EventBuilder:
        """Builder for :class:`TaskStatusChangedEvent`."""

        def build(sequence: int) -> TaskEvent:
            return TaskStatusChangedEvent(
                sequence=sequence,
                event_id=self._ids.new_event_id(),
                task_id=task_id,
                occurred_at=self._clock.now(),
                actor=self._actor,
                payload=payload,
            )

        return build

    def assignment_started(self, task_id: str, payload: AssignmentStartedPayload) -> EventBuilder:
        """Builder for :class:`AssignmentStartedEvent`."""

        def build(sequence: int) -> TaskEvent:
            return AssignmentStartedEvent(
                sequence=sequence,
                event_id=self._ids.new_event_id(),
                task_id=task_id,
                occurred_at=self._clock.now(),
                actor=self._actor,
                payload=payload,
            )

        return build

    def checkpoint_created(self, task_id: str, payload: CheckpointCreatedPayload) -> EventBuilder:
        """Builder for :class:`CheckpointCreatedEvent`."""

        def build(sequence: int) -> TaskEvent:
            return CheckpointCreatedEvent(
                sequence=sequence,
                event_id=self._ids.new_event_id(),
                task_id=task_id,
                occurred_at=self._clock.now(),
                actor=self._actor,
                payload=payload,
            )

        return build

    def handoff_completed(self, task_id: str, payload: HandoffCompletedPayload) -> EventBuilder:
        """Builder for :class:`HandoffCompletedEvent`."""

        def build(sequence: int) -> TaskEvent:
            return HandoffCompletedEvent(
                sequence=sequence,
                event_id=self._ids.new_event_id(),
                task_id=task_id,
                occurred_at=self._clock.now(),
                actor=self._actor,
                payload=payload,
            )

        return build
