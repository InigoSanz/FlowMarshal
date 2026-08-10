"""Turns an event log into a :class:`TaskState`.

Deliberately pure: no I/O, no Git, no Typer, no Rich, no clock. The same
sequence of events always produces the same state, which is what makes
``state.yaml`` disposable and ``flowmarshal task rebuild-state --check``
meaningful.

The projector is also the place where impossible histories are caught. It
refuses to invent a plausible state from an event that cannot follow the one
before it, because a projection that quietly disagrees with the log is worse
than an error.
"""

from __future__ import annotations

from collections.abc import Iterable

from flowmarshal.domain.assignments import Assignment, AssignmentStatus
from flowmarshal.domain.events import (
    AgentExecutionBlockedEvent,
    AgentExecutionFinishedEvent,
    AgentExecutionStartedEvent,
    AssignmentCompletedEvent,
    AssignmentCreatedEvent,
    AssignmentStartedEvent,
    CheckpointCreatedEvent,
    EventType,
    HandoffCompletedEvent,
    PlanApprovedEvent,
    PlanProposedEvent,
    PlanRejectedEvent,
    PlanRevisedEvent,
    TaskCreatedEvent,
    TaskEvent,
    TaskStatusChangedEvent,
    WorkspacePreparedEvent,
    WorkspaceRemovedEvent,
)
from flowmarshal.domain.plans import PlanRevisionRef, PlanStatus, TaskPlan
from flowmarshal.domain.runs import (
    ExecutionOutcome,
    ExecutionStatus,
    ExecutionSummary,
    ExecutionTrigger,
    assignment_status_for,
)
from flowmarshal.domain.tasks import CheckpointRef, TaskState, TaskStatus
from flowmarshal.domain.workspaces import Workspace, WorkspaceKind, WorkspaceStatus
from flowmarshal.errors import InvalidTransitionError, ProjectionError

__all__ = ["TaskProjector", "project_task"]

#: Statuses an assignment may be in when a new execution starts. A blocked or
#: waiting assignment is resumable: that is what ``continue-assignment`` is for.
_STARTABLE_ASSIGNMENT_STATUSES: frozenset[AssignmentStatus] = frozenset(
    {
        AssignmentStatus.PENDING,
        AssignmentStatus.READY,
        AssignmentStatus.WAITING_FOR_USER,
        AssignmentStatus.BLOCKED,
        AssignmentStatus.BLOCKED_QUOTA,
    }
)

#: Statuses from which an assignment may be recorded as completed.
_COMPLETABLE_ASSIGNMENT_STATUSES: frozenset[AssignmentStatus] = frozenset(
    {AssignmentStatus.RUNNING, AssignmentStatus.WAITING_FOR_USER}
)


def _execution_status(value: str) -> ExecutionStatus:
    """Parse a status from an event, tolerating one written by a newer build."""
    try:
        return ExecutionStatus(value)
    except ValueError:
        return ExecutionStatus.FAILED


def _execution_outcome(value: str) -> ExecutionOutcome:
    try:
        return ExecutionOutcome(value)
    except ValueError:
        return ExecutionOutcome.FAILED


def _execution_trigger(value: str) -> ExecutionTrigger:
    try:
        return ExecutionTrigger(value)
    except ValueError:
        return ExecutionTrigger.RUN


class TaskProjector:
    """Folds events into state."""

    __slots__ = ()

    def project(self, events: Iterable[TaskEvent]) -> TaskState:
        """Build the state described by ``events``.

        Args:
            events: The complete log, in order, starting at sequence 1.

        Returns:
            The state after the last event.

        Raises:
            ProjectionError: The log is empty, does not start with
                ``TASK_CREATED``, or its sequences are not contiguous.
            InvalidTransitionError: An event cannot follow the state before it.
        """
        return project_task(events)


def project_task(events: Iterable[TaskEvent]) -> TaskState:
    """Functional form of :meth:`TaskProjector.project`."""
    ordered = list(events)
    if not ordered:
        msg = "cannot project a task from an empty event log"
        raise ProjectionError(msg)

    _require_contiguous(ordered)

    first = ordered[0]
    if not isinstance(first, TaskCreatedEvent):
        raise InvalidTransitionError(
            first.sequence,
            str(first.event_type),
            f"the first event of a task must be {EventType.TASK_CREATED}",
        )

    builder = _StateBuilder(first)
    for event in ordered[1:]:
        builder.apply(event)
    return builder.build()


def _require_contiguous(events: list[TaskEvent]) -> None:
    for expected, event in enumerate(events, start=1):
        if event.sequence != expected:
            msg = (
                f"event log is not contiguous: expected sequence {expected}, "
                f"found {event.sequence} ({event.event_type})"
            )
            raise ProjectionError(msg)


class _StateBuilder:
    """Mutable accumulator, converted to a frozen :class:`TaskState` at the end."""

    __slots__ = (
        "_assignments",
        "_checkpoints",
        "_created_at",
        "_executions",
        "_last_sequence",
        "_plans",
        "_status",
        "_task_id",
        "_title",
        "_updated_at",
        "_workspaces",
    )

    def __init__(self, created: TaskCreatedEvent) -> None:
        self._task_id = created.task_id
        self._title = created.payload.title
        self._status = TaskStatus.CREATED
        self._created_at = created.occurred_at
        self._updated_at = created.occurred_at
        self._last_sequence = created.sequence
        self._assignments: dict[str, Assignment] = {}
        self._checkpoints: list[CheckpointRef] = []
        self._workspaces: dict[str, Workspace] = {}
        self._plans: dict[str, TaskPlan] = {}
        self._executions: dict[str, ExecutionSummary] = {}

    def build(self) -> TaskState:
        return TaskState(
            task_id=self._task_id,
            title=self._title,
            status=self._status,
            created_at=self._created_at,
            updated_at=self._updated_at,
            last_sequence=self._last_sequence,
            assignments=list(self._assignments.values()),
            checkpoints=list(self._checkpoints),
            workspaces=list(self._workspaces.values()),
            plans=list(self._plans.values()),
            executions=list(self._executions.values()),
        )

    def apply(self, event: TaskEvent) -> None:
        """Apply one event, rejecting it when the state does not allow it."""
        if isinstance(event, TaskCreatedEvent):
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"task {self._task_id} was already created at sequence 1",
            )
        if isinstance(event, TaskStatusChangedEvent):
            self._apply_status_changed(event)
        elif isinstance(event, AssignmentCreatedEvent):
            self._apply_assignment_created(event)
        elif isinstance(event, WorkspacePreparedEvent):
            self._apply_workspace_prepared(event)
        elif isinstance(event, WorkspaceRemovedEvent):
            self._apply_workspace_removed(event)
        elif isinstance(event, AssignmentStartedEvent):
            self._apply_assignment_started(event)
        elif isinstance(event, AssignmentCompletedEvent):
            self._apply_assignment_completed(event)
        elif isinstance(event, CheckpointCreatedEvent):
            self._apply_checkpoint_created(event)
        elif isinstance(event, HandoffCompletedEvent):
            self._apply_handoff_completed(event)
        elif isinstance(event, PlanProposedEvent):
            self._apply_plan_proposed(event)
        elif isinstance(event, PlanRevisedEvent):
            self._apply_plan_revised(event)
        elif isinstance(event, PlanApprovedEvent):
            self._apply_plan_approved(event)
        elif isinstance(event, PlanRejectedEvent):
            self._apply_plan_rejected(event)
        elif isinstance(event, AgentExecutionStartedEvent):
            self._apply_execution_started(event)
        elif isinstance(event, AgentExecutionFinishedEvent):
            self._apply_execution_finished(event)
        elif isinstance(event, AgentExecutionBlockedEvent):
            self._apply_execution_blocked(event)

        self._last_sequence = event.sequence
        self._updated_at = event.occurred_at

    # ------------------------------------------------------------------ #

    def _apply_status_changed(self, event: TaskStatusChangedEvent) -> None:
        payload = event.payload
        if payload.previous is not self._status:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"it records a transition from {payload.previous} but the task is {self._status}",
            )
        if payload.previous is payload.current:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"it does not change anything (both sides are {payload.current})",
            )
        self._status = payload.current

    def _apply_assignment_created(self, event: AssignmentCreatedEvent) -> None:
        payload = event.payload
        self._require_task_is_open(event)
        if payload.assignment_id in self._assignments:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"assignment {payload.assignment_id} already exists",
            )
        self._assignments[payload.assignment_id] = Assignment(
            assignment_id=payload.assignment_id,
            task_id=self._task_id,
            agent_id=payload.agent_id,
            status=AssignmentStatus.PENDING,
            created_at=event.occurred_at,
            updated_at=event.occurred_at,
            predecessor_assignment_id=payload.predecessor_assignment_id,
            workspace_id=payload.workspace_id,
        )

    def _apply_workspace_prepared(self, event: WorkspacePreparedEvent) -> None:
        payload = event.payload
        self._require_task_is_open(event)

        existing = self._workspaces.get(payload.workspace_id)
        if existing is not None and not existing.is_removed:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"workspace {payload.workspace_id} already exists",
            )
        if payload.kind is WorkspaceKind.INTEGRATION:
            self._reject_second_integration_workspace(event)

        assignment_ids: list[str] = []
        if payload.assignment_id is not None:
            assignment = self._require_assignment(event, payload.assignment_id)
            if assignment.is_terminal:
                raise InvalidTransitionError(
                    event.sequence,
                    str(event.event_type),
                    f"assignment {assignment.assignment_id} is {assignment.status}",
                )
            assignment_ids.append(payload.assignment_id)
            # A prepared workspace is what makes an assignment startable.
            self._assignments[payload.assignment_id] = assignment.model_copy(
                update={
                    "status": AssignmentStatus.READY,
                    "workspace_id": payload.workspace_id,
                    "updated_at": event.occurred_at,
                }
            )

        self._workspaces[payload.workspace_id] = Workspace(
            id=payload.workspace_id,
            task_id=self._task_id,
            kind=payload.kind,
            repository_root=payload.repository_root,
            worktree_path=payload.worktree_path,
            branch_name=payload.branch_name,
            base_commit=payload.base_commit,
            created_at=event.occurred_at,
            assignment_ids=assignment_ids,
            active_assignment_id=payload.assignment_id,
            status=WorkspaceStatus.READY,
        )

    def _apply_workspace_removed(self, event: WorkspaceRemovedEvent) -> None:
        payload = event.payload
        workspace = self._workspaces.get(payload.workspace_id)
        if workspace is None:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"workspace {payload.workspace_id} does not exist on task {self._task_id}",
            )
        if workspace.is_removed:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"workspace {payload.workspace_id} was already removed",
            )
        self._workspaces[payload.workspace_id] = workspace.model_copy(
            update={
                "status": WorkspaceStatus.REMOVED,
                "active_assignment_id": None,
                "removed_at": event.occurred_at,
                "branch_deleted": payload.branch_deleted,
            }
        )

    def _apply_assignment_started(self, event: AssignmentStartedEvent) -> None:
        payload = event.payload
        if self._status is not TaskStatus.ACTIVE:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"the task is {self._status}; an assignment can only start on an "
                f"{TaskStatus.ACTIVE} task",
            )

        existing = self._assignments.get(payload.assignment_id)
        if existing is None:
            # Phase 2 logs have no ASSIGNMENT_CREATED: back then, starting was
            # what brought an assignment into being. Those logs stay readable.
            self._assignments[payload.assignment_id] = Assignment(
                assignment_id=payload.assignment_id,
                task_id=self._task_id,
                agent_id=payload.agent_id,
                status=AssignmentStatus.RUNNING,
                created_at=event.occurred_at,
                updated_at=event.occurred_at,
                execution_id=payload.execution_id,
                workspace_id=payload.workspace_id,
            )
            return

        if existing.status not in {AssignmentStatus.PENDING, AssignmentStatus.READY}:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"assignment {existing.assignment_id} is {existing.status}; only a "
                f"{AssignmentStatus.PENDING} or {AssignmentStatus.READY} assignment can start",
            )

        self._assignments[payload.assignment_id] = existing.model_copy(
            update={
                "status": AssignmentStatus.RUNNING,
                "execution_id": payload.execution_id,
                "workspace_id": payload.workspace_id or existing.workspace_id,
                "updated_at": event.occurred_at,
            }
        )

    def _apply_assignment_completed(self, event: AssignmentCompletedEvent) -> None:
        payload = event.payload
        assignment = self._require_assignment(event, payload.assignment_id)
        # RUNNING covers the phase 4 fake-completion path. WAITING_FOR_USER is
        # where a real agent's finished execution leaves the assignment: the
        # process is over, and a human accepts the work explicitly (ADR-0014).
        if assignment.status not in _COMPLETABLE_ASSIGNMENT_STATUSES:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"assignment {assignment.assignment_id} is {assignment.status}; only a "
                f"{AssignmentStatus.RUNNING} or {AssignmentStatus.WAITING_FOR_USER} "
                f"assignment can complete",
            )
        self._assignments[payload.assignment_id] = assignment.model_copy(
            update={
                "status": AssignmentStatus.COMPLETED,
                "completion_summary": payload.summary,
                "updated_at": event.occurred_at,
            }
        )

    # -- executions ----------------------------------------------------- #

    def _apply_execution_started(self, event: AgentExecutionStartedEvent) -> None:
        payload = event.payload
        if self._status is not TaskStatus.ACTIVE:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"the task is {self._status}; an execution can only start on an "
                f"{TaskStatus.ACTIVE} task",
            )
        if payload.execution_id in self._executions:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"execution {payload.execution_id} was already started",
            )

        assignment = self._require_assignment(event, payload.assignment_id)
        if assignment.status not in _STARTABLE_ASSIGNMENT_STATUSES:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"assignment {assignment.assignment_id} is {assignment.status}; a new "
                f"execution needs it to be startable or resumable",
            )

        self._executions[payload.execution_id] = ExecutionSummary(
            execution_id=payload.execution_id,
            assignment_id=payload.assignment_id,
            agent_id=payload.agent_id,
            status=ExecutionStatus.RUNNING,
            trigger=_execution_trigger(payload.trigger),
            started_at=event.occurred_at,
            process_id=payload.process_id,
            invocation_profile=payload.invocation_profile,
            model=payload.model,
        )
        self._assignments[payload.assignment_id] = assignment.model_copy(
            update={
                "status": AssignmentStatus.RUNNING,
                "execution_id": payload.execution_id,
                "workspace_id": payload.workspace_id or assignment.workspace_id,
                "updated_at": event.occurred_at,
            }
        )

    def _apply_execution_finished(self, event: AgentExecutionFinishedEvent) -> None:
        payload = event.payload
        execution = self._require_execution(event, payload.execution_id)
        status = _execution_status(payload.status)

        self._executions[payload.execution_id] = execution.model_copy(
            update={
                "status": status,
                "outcome": _execution_outcome(payload.outcome),
                "finished_at": event.occurred_at,
                "exit_code": payload.exit_code,
                "session_id": payload.session_id or execution.session_id,
                "summary": payload.summary,
                "scope_violations": payload.scope_violations,
                "unexpected_commits": payload.unexpected_commits,
                "duration_seconds": payload.duration_seconds,
            }
        )

        # The assignment follows the execution, but never all the way to
        # COMPLETED: a process exiting cleanly is not a finished assignment.
        assignment = self._require_assignment(event, payload.assignment_id)
        next_status = assignment_status_for(status)
        if next_status is not None and assignment.status is AssignmentStatus.RUNNING:
            self._assignments[payload.assignment_id] = assignment.model_copy(
                update={"status": next_status, "updated_at": event.occurred_at}
            )

    def _apply_execution_blocked(self, event: AgentExecutionBlockedEvent) -> None:
        """Annotate an execution with what the user has to resolve.

        Deliberately does not move the assignment: ``AGENT_EXECUTION_FINISHED``
        owns every status transition, so there is exactly one place where an
        assignment's status can change because of an execution.
        """
        payload = event.payload
        execution = self._require_execution(event, payload.execution_id)
        self._executions[payload.execution_id] = execution.model_copy(
            update={
                "blocked_detail": payload.detail,
                "suggested_command": payload.suggested_command,
            }
        )

    def _require_execution(self, event: TaskEvent, execution_id: str) -> ExecutionSummary:
        execution = self._executions.get(execution_id)
        if execution is None:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"execution {execution_id} was never started",
            )
        return execution

    # -- plans ---------------------------------------------------------- #

    def _apply_plan_proposed(self, event: PlanProposedEvent) -> None:
        payload = event.payload
        self._require_task_is_open(event)
        if payload.plan_id in self._plans:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"plan {payload.plan_id} already exists",
            )
        self._plans[payload.plan_id] = TaskPlan(
            plan_id=payload.plan_id,
            task_id=self._task_id,
            status=PlanStatus.PROPOSED,
            coordinator_agent=payload.coordinator_agent,
            candidate_agents=list(payload.candidate_agents),
            created_at=event.occurred_at,
            updated_at=event.occurred_at,
            revisions=[
                PlanRevisionRef(
                    revision=payload.revision,
                    digest=payload.digest,
                    artifact_path=payload.artifact_path,
                    created_at=event.occurred_at,
                    summary=payload.summary,
                    assignment_count=payload.assignment_count,
                    error_count=payload.error_count,
                    warning_count=payload.warning_count,
                )
            ],
        )

    def _apply_plan_revised(self, event: PlanRevisedEvent) -> None:
        payload = event.payload
        plan = self._require_plan(event, payload.plan_id)
        if plan.is_frozen:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"plan {plan.plan_id} is {plan.status} and cannot be revised",
            )
        if payload.revision != plan.latest_revision_number + 1:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"revision {payload.revision} does not follow {plan.latest_revision_number}",
            )
        self._plans[plan.plan_id] = plan.model_copy(
            update={
                "updated_at": event.occurred_at,
                "revisions": [
                    *plan.revisions,
                    PlanRevisionRef(
                        revision=payload.revision,
                        digest=payload.digest,
                        artifact_path=payload.artifact_path,
                        created_at=event.occurred_at,
                        summary=payload.summary,
                        assignment_count=payload.assignment_count,
                        error_count=payload.error_count,
                        warning_count=payload.warning_count,
                        reason=payload.reason,
                    ),
                ],
            }
        )

    def _apply_plan_approved(self, event: PlanApprovedEvent) -> None:
        """Approve a revision and materialise every assignment it proposed.

        One event, all of them. There is no observable state in which half a
        plan exists (ADR-0011).
        """
        payload = event.payload
        plan = self._require_plan(event, payload.plan_id)

        if plan.is_frozen:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"plan {plan.plan_id} is already {plan.status}",
            )
        if plan.revision(payload.revision) is None:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"plan {plan.plan_id} has no revision {payload.revision}",
            )
        if payload.revision != plan.latest_revision_number:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"revision {payload.revision} is not the latest ({plan.latest_revision_number})",
            )
        for mapping in payload.assignments:
            if mapping.assignment_id in self._assignments:
                raise InvalidTransitionError(
                    event.sequence,
                    str(event.event_type),
                    f"assignment {mapping.assignment_id} already exists",
                )

        for mapping in payload.assignments:
            self._assignments[mapping.assignment_id] = Assignment(
                assignment_id=mapping.assignment_id,
                task_id=self._task_id,
                agent_id=mapping.agent_id,
                status=AssignmentStatus.PENDING,
                created_at=event.occurred_at,
                updated_at=event.occurred_at,
                plan_id=plan.plan_id,
                plan_revision=payload.revision,
                plan_assignment_key=mapping.key,
                role=mapping.role,
                goal=mapping.goal,
                depends_on=list(mapping.depends_on),
                path_claims=list(mapping.path_claims),
                acceptance_criteria=list(mapping.acceptance_criteria),
                verification_checks=list(mapping.verification_checks),
            )

        self._plans[plan.plan_id] = plan.model_copy(
            update={
                "status": PlanStatus.APPROVED,
                "approved_revision": payload.revision,
                "updated_at": event.occurred_at,
            }
        )

    def _apply_plan_rejected(self, event: PlanRejectedEvent) -> None:
        payload = event.payload
        plan = self._require_plan(event, payload.plan_id)
        if plan.is_frozen:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"plan {plan.plan_id} is already {plan.status}",
            )
        self._plans[plan.plan_id] = plan.model_copy(
            update={
                "status": PlanStatus.REJECTED,
                "rejected_revision": payload.revision,
                "rejection_reason": payload.reason,
                "updated_at": event.occurred_at,
            }
        )

    def _require_plan(self, event: TaskEvent, plan_id: str) -> TaskPlan:
        plan = self._plans.get(plan_id)
        if plan is None:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"plan {plan_id} does not exist on task {self._task_id}",
            )
        return plan

    def _require_task_is_open(self, event: TaskEvent) -> None:
        if self._status in {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"the task is {self._status} and accepts no further work",
            )

    def _reject_second_integration_workspace(self, event: TaskEvent) -> None:
        for candidate in self._workspaces.values():
            if candidate.kind is WorkspaceKind.INTEGRATION and not candidate.is_removed:
                raise InvalidTransitionError(
                    event.sequence,
                    str(event.event_type),
                    f"task {self._task_id} already has an integration workspace "
                    f"({candidate.id}); there can only be one at a time",
                )

    def _apply_checkpoint_created(self, event: CheckpointCreatedEvent) -> None:
        payload = event.payload
        assignment = self._require_assignment(event, payload.assignment_id)
        if assignment.is_terminal:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"assignment {assignment.assignment_id} is {assignment.status}",
            )
        if any(item.checkpoint_id == payload.checkpoint_id for item in self._checkpoints):
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"checkpoint {payload.checkpoint_id} already exists",
            )
        self._checkpoints.append(
            CheckpointRef(
                checkpoint_id=payload.checkpoint_id,
                assignment_id=payload.assignment_id,
                agent_id=payload.agent_id,
                created_at=event.occurred_at,
                branch=payload.branch,
                head_commit=payload.head_commit,
                is_dirty=payload.is_dirty,
            )
        )

    def _apply_handoff_completed(self, event: HandoffCompletedEvent) -> None:
        payload = event.payload
        source = self._require_assignment(event, payload.source_assignment_id)

        if not source.is_transferable:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"assignment {source.assignment_id} is {source.status} and cannot be handed off",
            )
        if payload.source_final_status is not AssignmentStatus.HANDED_OFF:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"a handed-off assignment must end as {AssignmentStatus.HANDED_OFF}, "
                f"not {payload.source_final_status}",
            )
        if payload.target_assignment_id in self._assignments:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"assignment {payload.target_assignment_id} already exists",
            )
        if not any(item.checkpoint_id == payload.checkpoint_id for item in self._checkpoints):
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"checkpoint {payload.checkpoint_id} was never recorded, so there is nothing "
                f"to hand over",
            )

        # A handoff continues the same line of work, so the incoming assignment
        # inherits the workspace instead of getting one of its own.
        workspace_id = payload.workspace_id or source.workspace_id

        # One event, both sides: the projection can never observe a source that
        # was handed off to an assignment that does not exist yet.
        self._assignments[source.assignment_id] = source.model_copy(
            update={
                "status": AssignmentStatus.HANDED_OFF,
                "updated_at": event.occurred_at,
            }
        )
        self._assignments[payload.target_assignment_id] = Assignment(
            assignment_id=payload.target_assignment_id,
            task_id=self._task_id,
            agent_id=payload.target_agent_id,
            status=AssignmentStatus.READY,
            created_at=event.occurred_at,
            updated_at=event.occurred_at,
            predecessor_assignment_id=source.assignment_id,
            predecessor_agent_id=source.agent_id,
            source_checkpoint_id=payload.checkpoint_id,
            handoff_reason=payload.reason,
            workspace_id=workspace_id,
        )

        if workspace_id is not None:
            workspace = self._workspaces.get(workspace_id)
            if workspace is None:
                raise InvalidTransitionError(
                    event.sequence,
                    str(event.event_type),
                    f"workspace {workspace_id} does not exist on task {self._task_id}",
                )
            if workspace.is_removed:
                raise InvalidTransitionError(
                    event.sequence,
                    str(event.event_type),
                    f"workspace {workspace_id} was removed and cannot take over work",
                )
            self._workspaces[workspace_id] = workspace.model_copy(
                update={
                    "active_assignment_id": payload.target_assignment_id,
                    "assignment_ids": [
                        *workspace.assignment_ids,
                        payload.target_assignment_id,
                    ],
                }
            )

    def _require_assignment(self, event: TaskEvent, assignment_id: str) -> Assignment:
        assignment = self._assignments.get(assignment_id)
        if assignment is None:
            raise InvalidTransitionError(
                event.sequence,
                str(event.event_type),
                f"assignment {assignment_id} does not exist on task {self._task_id}",
            )
        return assignment
