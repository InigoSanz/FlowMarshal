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
from flowmarshal.domain.plans import (
    ApprovedAssignmentMapping,
    IntegrationStrategy,
    PlanExecutionMode,
)
from flowmarshal.domain.tasks import TaskStatus
from flowmarshal.domain.workspaces import WorkspaceKind

__all__ = [
    "EVENT_SCHEMA_VERSION",
    "LOCAL_USER",
    "TASK_EVENT_ADAPTER",
    "ActorType",
    "AgentExecutionBlockedEvent",
    "AgentExecutionBlockedPayload",
    "AgentExecutionFinishedEvent",
    "AgentExecutionFinishedPayload",
    "AgentExecutionStartedEvent",
    "AgentExecutionStartedPayload",
    "AssignmentCompletedEvent",
    "AssignmentCompletedPayload",
    "AssignmentCreatedEvent",
    "AssignmentCreatedPayload",
    "AssignmentStartedEvent",
    "AssignmentStartedPayload",
    "CheckpointCreatedEvent",
    "CheckpointCreatedPayload",
    "EventActor",
    "EventBuilder",
    "EventType",
    "HandoffCompletedEvent",
    "HandoffCompletedPayload",
    "PlanApprovedEvent",
    "PlanApprovedPayload",
    "PlanProposedEvent",
    "PlanProposedPayload",
    "PlanRejectedEvent",
    "PlanRejectedPayload",
    "PlanRevisedEvent",
    "PlanRevisedPayload",
    "TaskCreatedEvent",
    "TaskCreatedPayload",
    "TaskEvent",
    "TaskEventFactory",
    "TaskStatusChangedEvent",
    "TaskStatusChangedPayload",
    "WorkspacePreparedEvent",
    "WorkspacePreparedPayload",
    "WorkspaceRemovedEvent",
    "WorkspaceRemovedPayload",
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
    ASSIGNMENT_CREATED = "ASSIGNMENT_CREATED"
    ASSIGNMENT_STARTED = "ASSIGNMENT_STARTED"
    ASSIGNMENT_COMPLETED = "ASSIGNMENT_COMPLETED"
    WORKSPACE_PREPARED = "WORKSPACE_PREPARED"
    WORKSPACE_REMOVED = "WORKSPACE_REMOVED"
    CHECKPOINT_CREATED = "CHECKPOINT_CREATED"
    HANDOFF_COMPLETED = "HANDOFF_COMPLETED"
    PLAN_PROPOSED = "PLAN_PROPOSED"
    PLAN_REVISED = "PLAN_REVISED"
    PLAN_APPROVED = "PLAN_APPROVED"
    PLAN_REJECTED = "PLAN_REJECTED"
    AGENT_EXECUTION_STARTED = "AGENT_EXECUTION_STARTED"
    AGENT_EXECUTION_FINISHED = "AGENT_EXECUTION_FINISHED"
    AGENT_EXECUTION_BLOCKED = "AGENT_EXECUTION_BLOCKED"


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


class AssignmentCreatedPayload(BaseModel):
    """An assignment was declared, before anything runs.

    Separating creation from starting is what lets a plan lay out several
    assignments and prepare their workspaces before any agent moves (ADR-0009).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    assignment_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    predecessor_assignment_id: str | None = None
    workspace_id: str | None = None
    """Set when the assignment inherits an existing workspace."""


class AssignmentStartedPayload(BaseModel):
    """An assignment began running under its agent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    assignment_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    execution_id: str = Field(min_length=1)
    workspace_id: str | None = None
    """Workspace the agent runs in. ``None`` in phase 2 logs."""


class WorkspacePreparedPayload(BaseModel):
    """A Git worktree was created and verified against git itself."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    workspace_id: str = Field(min_length=1)
    kind: WorkspaceKind = WorkspaceKind.ASSIGNMENT
    assignment_id: str | None = None
    """``None`` for an integration workspace, which belongs to no agent."""

    repository_root: Path
    worktree_path: Path
    branch_name: str = Field(min_length=1)
    base_commit: str = Field(min_length=1)

    head_commit: str | None = None
    """HEAD git reported after creation."""

    verified: bool = False
    """True when git confirmed the worktree, its branch and its HEAD."""


class AssignmentCompletedPayload(BaseModel):
    """An assignment finished its work."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    assignment_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    summary: str = Field(min_length=1, max_length=4000)
    checkpoint_id: str | None = None
    """Evidence captured at completion, when there is any."""


class PlanProposedPayload(BaseModel):
    """A plan was proposed. Nothing is materialised by this."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan_id: str = Field(min_length=1)
    revision: int = Field(ge=1)
    coordinator_agent: str = Field(min_length=1)
    candidate_agents: list[str] = Field(default_factory=list)
    digest: str = Field(min_length=1)
    artifact_path: str = Field(min_length=1)
    """Relative to the task directory, so the projection stays portable."""

    summary: str = ""
    assignment_count: int = Field(default=0, ge=0)
    error_count: int = Field(default=0, ge=0)
    warning_count: int = Field(default=0, ge=0)
    source: str = "planner"
    """``planner`` or ``import``, so the history says where the plan came from."""


class PlanRevisedPayload(BaseModel):
    """A new revision replaced the previous one as the head of a plan."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan_id: str = Field(min_length=1)
    previous_revision: int = Field(ge=1)
    revision: int = Field(ge=1)
    digest: str = Field(min_length=1)
    artifact_path: str = Field(min_length=1)
    summary: str = ""
    assignment_count: int = Field(default=0, ge=0)
    error_count: int = Field(default=0, ge=0)
    warning_count: int = Field(default=0, ge=0)
    reason: str | None = None
    source: str = "revise"


class PlanApprovedPayload(BaseModel):
    """A revision was approved and its assignments materialised.

    One event, every assignment. Emitting an ``ASSIGNMENT_CREATED`` per
    assignment would leave a window where a crash materialised half a plan, and
    half a plan is not a plan (ADR-0011).

    It carries everything the projector needs, so the projector never has to
    read a file to rebuild the assignments.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan_id: str = Field(min_length=1)
    revision: int = Field(ge=1)
    digest: str = Field(min_length=1)
    coordinator_agent: str = Field(min_length=1)

    strategy_summary: str = ""
    execution_mode: PlanExecutionMode = PlanExecutionMode.SINGLE

    assignments: list[ApprovedAssignmentMapping] = Field(min_length=1)
    """Planned keys resolved to real ids, with dependencies already translated."""

    integration_strategy: IntegrationStrategy = IntegrationStrategy.MERGE
    integration_order: list[str] = Field(default_factory=list)
    """Real assignment ids, in the declared integration order."""

    required_checks: list[str] = Field(default_factory=list)
    accepted_warnings: int = Field(default=0, ge=0)


class AgentExecutionStartedPayload(BaseModel):
    """A process was launched. The detail of what it did lives under ``runs/``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    execution_id: str = Field(min_length=1)
    assignment_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    workspace_id: str | None = None
    trigger: str = "RUN"
    invocation_profile: str = ""
    safety_level: str = ""
    model: str | None = None
    process_id: int | None = None
    resumed_session_id: str | None = None
    """Set when this turn continued a provider session rather than starting one."""


class AgentExecutionFinishedPayload(BaseModel):
    """A process ended. Not a statement about the assignment being done."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    execution_id: str = Field(min_length=1)
    assignment_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    status: str = Field(min_length=1)
    outcome: str = Field(min_length=1)
    exit_code: int | None = None
    duration_seconds: float = Field(default=0.0, ge=0)
    session_id: str | None = None
    summary: str = Field(default="", max_length=2000)
    scope_violations: int = Field(default=0, ge=0)
    unexpected_commits: int = Field(default=0, ge=0)


class AgentExecutionBlockedPayload(BaseModel):
    """A process stopped on something only a human can clear."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    execution_id: str = Field(min_length=1)
    assignment_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    outcome: str = Field(min_length=1)
    """QUOTA, AUTH_REQUIRED, PERMISSION_REQUIRED, NEEDS_INPUT, TIMEOUT..."""

    detail: str = Field(default="", max_length=2000)
    suggested_command: str = Field(default="", max_length=500)
    """What the user can do next, e.g. a handoff to another agent."""


class PlanRejectedPayload(BaseModel):
    """A plan was turned down. Its artefacts are kept."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan_id: str = Field(min_length=1)
    revision: int = Field(ge=1)
    """The revision the user was looking at when they rejected it."""

    reason: str = Field(min_length=1, max_length=2000)


class WorkspaceRemovedPayload(BaseModel):
    """A worktree was retired."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    workspace_id: str = Field(min_length=1)
    previous_path: Path
    branch_name: str = Field(min_length=1)
    branch_deleted: bool = False
    """Branches are kept by default; deleting one is a separate, explicit ask."""

    forced: bool = False
    was_dirty: bool = False
    pending_changes: int = Field(default=0, ge=0)
    reason: str | None = None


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

    workspace_id: str | None = None
    """Workspace both sides share. ``None`` in phase 2 logs, which had none.

    A handoff never creates a workspace: the incoming session continues in the
    same worktree, on the same branch, with the same uncommitted work.
    """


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


class AssignmentCreatedEvent(TaskEventBase):
    """An assignment was declared, before anything runs."""

    event_type: Literal[EventType.ASSIGNMENT_CREATED] = EventType.ASSIGNMENT_CREATED
    payload: AssignmentCreatedPayload

    @property
    def agent_id(self) -> str | None:
        return self.payload.agent_id


class AssignmentStartedEvent(TaskEventBase):
    """An assignment started running."""

    event_type: Literal[EventType.ASSIGNMENT_STARTED] = EventType.ASSIGNMENT_STARTED
    payload: AssignmentStartedPayload

    @property
    def agent_id(self) -> str | None:
        return self.payload.agent_id


class AssignmentCompletedEvent(TaskEventBase):
    """An assignment finished its work."""

    event_type: Literal[EventType.ASSIGNMENT_COMPLETED] = EventType.ASSIGNMENT_COMPLETED
    payload: AssignmentCompletedPayload

    @property
    def agent_id(self) -> str | None:
        return self.payload.agent_id


class PlanProposedEvent(TaskEventBase):
    """A plan was proposed."""

    event_type: Literal[EventType.PLAN_PROPOSED] = EventType.PLAN_PROPOSED
    payload: PlanProposedPayload

    @property
    def agent_id(self) -> str | None:
        return self.payload.coordinator_agent


class PlanRevisedEvent(TaskEventBase):
    """A plan gained a new revision."""

    event_type: Literal[EventType.PLAN_REVISED] = EventType.PLAN_REVISED
    payload: PlanRevisedPayload


class PlanApprovedEvent(TaskEventBase):
    """A revision was approved and its assignments materialised, all at once."""

    event_type: Literal[EventType.PLAN_APPROVED] = EventType.PLAN_APPROVED
    payload: PlanApprovedPayload


class PlanRejectedEvent(TaskEventBase):
    """A plan was turned down."""

    event_type: Literal[EventType.PLAN_REJECTED] = EventType.PLAN_REJECTED
    payload: PlanRejectedPayload


class AgentExecutionStartedEvent(TaskEventBase):
    """A provider process was launched against an assignment."""

    event_type: Literal[EventType.AGENT_EXECUTION_STARTED] = EventType.AGENT_EXECUTION_STARTED
    payload: AgentExecutionStartedPayload

    @property
    def agent_id(self) -> str | None:
        return self.payload.agent_id


class AgentExecutionFinishedEvent(TaskEventBase):
    """A provider process ended, for whatever reason."""

    event_type: Literal[EventType.AGENT_EXECUTION_FINISHED] = EventType.AGENT_EXECUTION_FINISHED
    payload: AgentExecutionFinishedPayload

    @property
    def agent_id(self) -> str | None:
        return self.payload.agent_id


class AgentExecutionBlockedEvent(TaskEventBase):
    """A provider stopped for a reason the user has to resolve."""

    event_type: Literal[EventType.AGENT_EXECUTION_BLOCKED] = EventType.AGENT_EXECUTION_BLOCKED
    payload: AgentExecutionBlockedPayload

    @property
    def agent_id(self) -> str | None:
        return self.payload.agent_id


class WorkspacePreparedEvent(TaskEventBase):
    """A worktree was created and verified."""

    event_type: Literal[EventType.WORKSPACE_PREPARED] = EventType.WORKSPACE_PREPARED
    payload: WorkspacePreparedPayload


class WorkspaceRemovedEvent(TaskEventBase):
    """A worktree was retired."""

    event_type: Literal[EventType.WORKSPACE_REMOVED] = EventType.WORKSPACE_REMOVED
    payload: WorkspaceRemovedPayload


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
    | AssignmentCreatedEvent
    | AssignmentStartedEvent
    | AssignmentCompletedEvent
    | WorkspacePreparedEvent
    | WorkspaceRemovedEvent
    | CheckpointCreatedEvent
    | HandoffCompletedEvent
    | PlanProposedEvent
    | PlanRevisedEvent
    | PlanApprovedEvent
    | PlanRejectedEvent
    | AgentExecutionStartedEvent
    | AgentExecutionFinishedEvent
    | AgentExecutionBlockedEvent,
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

    def assignment_created(self, task_id: str, payload: AssignmentCreatedPayload) -> EventBuilder:
        """Builder for :class:`AssignmentCreatedEvent`."""

        def build(sequence: int) -> TaskEvent:
            return AssignmentCreatedEvent(
                sequence=sequence,
                event_id=self._ids.new_event_id(),
                task_id=task_id,
                occurred_at=self._clock.now(),
                actor=self._actor,
                payload=payload,
            )

        return build

    def assignment_completed(
        self, task_id: str, payload: AssignmentCompletedPayload
    ) -> EventBuilder:
        """Builder for :class:`AssignmentCompletedEvent`."""

        def build(sequence: int) -> TaskEvent:
            return AssignmentCompletedEvent(
                sequence=sequence,
                event_id=self._ids.new_event_id(),
                task_id=task_id,
                occurred_at=self._clock.now(),
                actor=self._actor,
                payload=payload,
            )

        return build

    def plan_proposed(self, task_id: str, payload: PlanProposedPayload) -> EventBuilder:
        """Builder for :class:`PlanProposedEvent`."""

        def build(sequence: int) -> TaskEvent:
            return PlanProposedEvent(
                sequence=sequence,
                event_id=self._ids.new_event_id(),
                task_id=task_id,
                occurred_at=self._clock.now(),
                actor=self._actor,
                payload=payload,
            )

        return build

    def plan_revised(self, task_id: str, payload: PlanRevisedPayload) -> EventBuilder:
        """Builder for :class:`PlanRevisedEvent`."""

        def build(sequence: int) -> TaskEvent:
            return PlanRevisedEvent(
                sequence=sequence,
                event_id=self._ids.new_event_id(),
                task_id=task_id,
                occurred_at=self._clock.now(),
                actor=self._actor,
                payload=payload,
            )

        return build

    def plan_approved(self, task_id: str, payload: PlanApprovedPayload) -> EventBuilder:
        """Builder for :class:`PlanApprovedEvent`."""

        def build(sequence: int) -> TaskEvent:
            return PlanApprovedEvent(
                sequence=sequence,
                event_id=self._ids.new_event_id(),
                task_id=task_id,
                occurred_at=self._clock.now(),
                actor=self._actor,
                payload=payload,
            )

        return build

    def plan_rejected(self, task_id: str, payload: PlanRejectedPayload) -> EventBuilder:
        """Builder for :class:`PlanRejectedEvent`."""

        def build(sequence: int) -> TaskEvent:
            return PlanRejectedEvent(
                sequence=sequence,
                event_id=self._ids.new_event_id(),
                task_id=task_id,
                occurred_at=self._clock.now(),
                actor=self._actor,
                payload=payload,
            )

        return build

    def agent_execution_started(
        self, task_id: str, payload: AgentExecutionStartedPayload
    ) -> EventBuilder:
        """Builder for :class:`AgentExecutionStartedEvent`."""

        def build(sequence: int) -> TaskEvent:
            return AgentExecutionStartedEvent(
                sequence=sequence,
                event_id=self._ids.new_event_id(),
                task_id=task_id,
                occurred_at=self._clock.now(),
                actor=self._actor,
                payload=payload,
            )

        return build

    def agent_execution_finished(
        self, task_id: str, payload: AgentExecutionFinishedPayload
    ) -> EventBuilder:
        """Builder for :class:`AgentExecutionFinishedEvent`."""

        def build(sequence: int) -> TaskEvent:
            return AgentExecutionFinishedEvent(
                sequence=sequence,
                event_id=self._ids.new_event_id(),
                task_id=task_id,
                occurred_at=self._clock.now(),
                actor=self._actor,
                payload=payload,
            )

        return build

    def agent_execution_blocked(
        self, task_id: str, payload: AgentExecutionBlockedPayload
    ) -> EventBuilder:
        """Builder for :class:`AgentExecutionBlockedEvent`."""

        def build(sequence: int) -> TaskEvent:
            return AgentExecutionBlockedEvent(
                sequence=sequence,
                event_id=self._ids.new_event_id(),
                task_id=task_id,
                occurred_at=self._clock.now(),
                actor=self._actor,
                payload=payload,
            )

        return build

    def workspace_prepared(self, task_id: str, payload: WorkspacePreparedPayload) -> EventBuilder:
        """Builder for :class:`WorkspacePreparedEvent`."""

        def build(sequence: int) -> TaskEvent:
            return WorkspacePreparedEvent(
                sequence=sequence,
                event_id=self._ids.new_event_id(),
                task_id=task_id,
                occurred_at=self._clock.now(),
                actor=self._actor,
                payload=payload,
            )

        return build

    def workspace_removed(self, task_id: str, payload: WorkspaceRemovedPayload) -> EventBuilder:
        """Builder for :class:`WorkspaceRemovedEvent`."""

        def build(sequence: int) -> TaskEvent:
            return WorkspaceRemovedEvent(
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
