"""Use case: a human accepts an assignment as finished.

The provisional half of a promise phase 7 will keep. FlowMarshal's rule is that
finishing is *proven*, not asserted - but the thing that proves it, the
verification engine, does not exist yet. So phase 5 substitutes the most honest
stand-in available: a person looks at what changed and says yes.

It is deliberately not a rubber stamp. Acceptance is refused unless the last
execution finished cleanly, and refused again if the agent went outside its
declared scope or left commits behind, until somebody says explicitly that they
looked at that too.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from flowmarshal.application.create_checkpoint import CreateCheckpointService
from flowmarshal.application.dependencies import TaskServices
from flowmarshal.application.scope_check import ScopeChecker
from flowmarshal.domain.assignments import Assignment, AssignmentStatus
from flowmarshal.domain.checkpoints import AgentCheckpointContribution, Checkpoint
from flowmarshal.domain.events import AssignmentCompletedPayload
from flowmarshal.domain.git import GitFileChange
from flowmarshal.domain.readiness import AssignmentReadiness, evaluate_readiness
from flowmarshal.domain.runs import ExecutionRecord, ExecutionStatus
from flowmarshal.domain.scope import ScopeReport
from flowmarshal.domain.tasks import TaskState
from flowmarshal.errors import (
    AssignmentNotAcceptableError,
    AssignmentNotFoundError,
    FlowMarshalError,
)
from flowmarshal.storage.execution_repository import ExecutionRepository

__all__ = ["AcceptAssignmentService", "AcceptancePreview", "AcceptedAssignment"]

logger = logging.getLogger(__name__)

#: Shown before accepting. Longer than this and the reviewer is not reading it.
MAX_PREVIEW_CHANGES = 40

HUMAN_ACCEPTANCE_NOTE = "Human acceptance; automated verification is not implemented until phase 7."


@dataclass(frozen=True, slots=True)
class AcceptancePreview:
    """What the user is shown before deciding."""

    assignment: Assignment
    execution: ExecutionRecord | None
    scope: ScopeReport
    changes: tuple[GitFileChange, ...]
    summary: str

    @property
    def requires_confirmation(self) -> bool:
        """True when the scope report needs explicit acknowledgement."""
        return self.scope.requires_confirmation


@dataclass(frozen=True, slots=True)
class AcceptedAssignment:
    """The outcome of accepting."""

    assignment: Assignment
    checkpoint: Checkpoint | None
    state: TaskState
    unblocked: tuple[str, ...]
    scope: ScopeReport
    accepted_scope_warnings: int = 0


class AcceptAssignmentService:
    """Records that a human judged an assignment finished."""

    __slots__ = ("_executions", "_scope", "_services")

    def __init__(self, services: TaskServices, executions: ExecutionRepository) -> None:
        self._services = services
        self._executions = executions
        self._scope = ScopeChecker(services.git)

    async def preview(self, task_id: str, assignment_id: str) -> AcceptancePreview:
        """Gather everything the reviewer needs, changing nothing.

        Raises:
            TaskNotFoundError: The task does not exist.
            AssignmentNotFoundError: The assignment does not belong to the task.
            AssignmentNotAcceptableError: No execution finished cleanly.
        """
        services = self._services
        await services.repository.load_spec(task_id)
        state = await services.project(task_id)
        assignment = self._require_assignment(state, task_id, assignment_id)
        record = await self._acceptable_execution(task_id, state, assignment)

        workspace = state.workspace_for(assignment_id)
        path = workspace.worktree_path if workspace else None
        changes: tuple[GitFileChange, ...] = ()
        scope = ScopeReport(assignment_id=assignment_id)

        if path is not None:
            scope = await self._scope.check(
                assignment,
                path,
                execution_id=record.execution_id if record else None,
                base_commit=workspace.base_commit if workspace else None,
            )
            try:
                changes = await services.git.status_changes(path)
            except FlowMarshalError:
                logger.warning("Could not read git status of %s", path, exc_info=True)

        return AcceptancePreview(
            assignment=assignment,
            execution=record,
            scope=scope,
            changes=changes[:MAX_PREVIEW_CHANGES],
            summary=record.summary if record else "",
        )

    async def execute(
        self,
        task_id: str,
        assignment_id: str,
        *,
        note: str | None = None,
        accept_scope_warnings: bool = False,
    ) -> AcceptedAssignment:
        """Accept the assignment, capturing a checkpoint as evidence.

        Raises:
            AssignmentNotAcceptableError: The last execution did not finish
                cleanly, or the scope report needs acknowledgement.
        """
        services = self._services
        spec = await services.repository.load_spec(task_id)
        preview = await self.preview(task_id, assignment_id)

        if preview.requires_confirmation and not accept_scope_warnings:
            raise AssignmentNotAcceptableError(
                assignment_id,
                _scope_refusal(preview.scope),
            )

        state = await services.project(task_id)
        assignment = self._require_assignment(state, task_id, assignment_id)
        workspace = state.workspace_for(assignment_id)

        checkpoint: Checkpoint | None = None
        try:
            captured = await CreateCheckpointService(services).capture(
                spec,
                assignment,
                workspace=workspace,
                contribution=_contribution(assignment, preview.execution),
            )
            checkpoint = captured.checkpoint
        except FlowMarshalError:
            # Evidence is valuable, not mandatory. A checkpoint that cannot be
            # captured must not block a human from recording their decision.
            logger.warning("Could not capture a checkpoint for %s", assignment_id, exc_info=True)

        summary = note or preview.summary or "Accepted by the user"
        await services.events.append(
            task_id,
            services.event_factory.assignment_completed(
                task_id,
                AssignmentCompletedPayload(
                    assignment_id=assignment_id,
                    agent_id=assignment.agent_id,
                    summary=f"{summary} [{HUMAN_ACCEPTANCE_NOTE}]"[:4000],
                    checkpoint_id=checkpoint.manifest.checkpoint_id if checkpoint else None,
                ),
            ),
        )

        refreshed = await services.refresh_state(task_id)
        accepted = refreshed.assignment(assignment_id)
        if accepted is None:  # pragma: no cover - just projected
            raise AssignmentNotFoundError(assignment_id, task_id, ())

        return AcceptedAssignment(
            assignment=accepted,
            checkpoint=checkpoint,
            state=refreshed,
            unblocked=_newly_unblocked(state, refreshed),
            scope=preview.scope,
            accepted_scope_warnings=len(preview.scope.violations)
            + len(preview.scope.unexpected_commits),
        )

    # ------------------------------------------------------------------ #

    async def _acceptable_execution(
        self, task_id: str, state: TaskState, assignment: Assignment
    ) -> ExecutionRecord | None:
        """The execution that justifies accepting, or a refusal explaining why not.

        The fake agent keeps its phase 4 path: ``task complete-assignment``
        exists for it, and acceptance is about real agent work.
        """
        latest = state.latest_execution(assignment.assignment_id)
        if latest is None:
            raise AssignmentNotAcceptableError(
                assignment.assignment_id,
                "no agent execution has been recorded for it. Run "
                f"'flowmarshal run {task_id} --assignment {assignment.assignment_id}' first.",
            )

        if latest.status is not ExecutionStatus.SUCCEEDED:
            raise AssignmentNotAcceptableError(
                assignment.assignment_id,
                f"its last execution ended as {latest.status.value}"
                + (f" ({latest.outcome.value})" if latest.outcome else "")
                + ". Only a clean finish can be accepted; start another turn with "
                f"'flowmarshal task continue-assignment {task_id} "
                f'--assignment {assignment.assignment_id} --message "..."\'.',
            )

        if assignment.status is AssignmentStatus.COMPLETED:
            raise AssignmentNotAcceptableError(
                assignment.assignment_id, "it has already been accepted"
            )

        try:
            return await self._executions.load(task_id, latest.execution_id)
        except FlowMarshalError:
            logger.warning("Could not read execution %s", latest.execution_id, exc_info=True)
            return None

    @staticmethod
    def _require_assignment(state: TaskState, task_id: str, assignment_id: str) -> Assignment:
        assignment = state.assignment(assignment_id)
        if assignment is None:
            raise AssignmentNotFoundError(
                assignment_id,
                task_id,
                tuple(item.assignment_id for item in state.assignments),
            )
        return assignment


def _contribution(
    assignment: Assignment, record: ExecutionRecord | None
) -> AgentCheckpointContribution:
    """Build the agent's side of a checkpoint from what its last run reported."""
    return AgentCheckpointContribution(
        agent_id=assignment.agent_id,
        execution_id=record.execution_id if record else (assignment.execution_id or "unknown"),
        summary=(record.summary if record else "") or "Accepted without an agent summary",
        completed=[],
        pending=[],
        failed_attempts=[],
        notes=HUMAN_ACCEPTANCE_NOTE,
    )


def _scope_refusal(scope: ScopeReport) -> str:
    """Explain what the reviewer has to acknowledge."""
    parts: list[str] = []
    if scope.violations:
        listed = ", ".join(item.path for item in scope.violations[:8])
        parts.append(f"{len(scope.violations)} change(s) outside the declared scope ({listed})")
    if scope.unexpected_commits:
        parts.append(
            f"{len(scope.unexpected_commits)} commit(s) the agent created, which FlowMarshal "
            f"did not ask for"
        )
    detail = "; ".join(parts)
    return (
        f"{detail}. Review them, then pass --accept-scope-warnings to accept anyway. "
        f"Nothing was reverted."
    )


def _newly_unblocked(before: TaskState, after: TaskState) -> tuple[str, ...]:
    """Assignments whose last dependency this acceptance satisfied."""
    previous = {item.assignment_id: item for item in before.assignments}
    current = {item.assignment_id: item for item in after.assignments}
    waiting = AssignmentReadiness.WAITING_FOR_DEPENDENCIES

    unblocked: list[str] = []
    for assignment_id, assignment in current.items():
        was = previous.get(assignment_id)
        if was is None:
            continue
        if (
            evaluate_readiness(was, previous).readiness is waiting
            and evaluate_readiness(assignment, current).readiness is not waiting
        ):
            unblocked.append(assignment_id)
    return tuple(unblocked)
