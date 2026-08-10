"""Use case: hand an assignment over to another agent."""

from __future__ import annotations

import logging

from flowmarshal.application.briefing import build_briefing
from flowmarshal.application.create_checkpoint import CreateCheckpointService
from flowmarshal.application.dependencies import TaskServices
from flowmarshal.domain.assignments import Assignment, AssignmentStatus
from flowmarshal.domain.checkpoints import AgentCheckpointContribution
from flowmarshal.domain.events import HandoffCompletedPayload
from flowmarshal.domain.execution import HandoffResult
from flowmarshal.domain.tasks import TaskState
from flowmarshal.errors import (
    AssignmentNotFoundError,
    AssignmentNotTransferableError,
    HandoffError,
)

__all__ = ["HandoffService"]

logger = logging.getLogger(__name__)


class HandoffService:
    """Transfers work from one assignment to a new one under another agent.

    Everything is validated before anything is written. The checkpoint is
    captured first, and only if it succeeds is a single ``HANDOFF_COMPLETED``
    appended. One event moves both sides, so the projection can never show a
    source handed off to a target that does not exist.

    The target assignment is left ``READY``. Phase 2 does not start it: deciding
    when the next agent picks the work up stays with the user until managed
    execution arrives in phase 5.

    Handing over to the same agent is allowed on purpose. That is the
    quota-reset case: an agent hits its usage limit and a fresh session of the
    same CLI continues from the checkpoint. What may not repeat is the
    assignment, not the agent.

    The workspace is **reused**, never recreated: a handoff is another session
    on the same line of work, so the incoming assignment inherits the worktree,
    the branch and every uncommitted change already in it (ADR-0009).
    """

    __slots__ = ("_checkpoints", "_services")

    def __init__(self, services: TaskServices) -> None:
        self._services = services
        self._checkpoints = CreateCheckpointService(services)

    async def execute(
        self,
        task_id: str,
        *,
        source_assignment_id: str,
        target_agent_id: str,
        reason: str | None = None,
    ) -> HandoffResult:
        """Hand ``source_assignment_id`` over to ``target_agent_id``.

        Raises:
            TaskNotFoundError: The task does not exist.
            AssignmentNotFoundError: The source does not belong to this task.
            AssignmentNotTransferableError: The source is already terminal.
            HandoffError: The transfer makes no sense, e.g. to the same agent.
            UnknownAgentError: The target agent is not registered.
            AgentNotExecutableError: The target cannot be driven in this phase.
            CheckpointError: The checkpoint failed; no handoff is recorded.
        """
        services = self._services
        spec = await services.repository.load_spec(task_id)
        state = await services.project(task_id)

        source = _require_transferable(state, task_id, source_assignment_id)

        # Validate the target before spending a checkpoint on it. Either kind of
        # agent qualifies from phase 5: the in-process fake, or a real CLI.
        services.assignable_agent(target_agent_id)

        # The incoming session continues in the same worktree, on the same
        # branch, with the same uncommitted work. No new workspace is created.
        workspace = state.workspace_for(source_assignment_id)
        if workspace is not None and workspace.is_removed:
            raise HandoffError(
                f"The workspace of assignment {source_assignment_id} ({workspace.id}) has been "
                f"removed, so there is nothing to hand over. Prepare a new workspace instead."
            )

        captured = await self._checkpoints.capture(
            spec, source, workspace=workspace, contribution=_contribution_for(state, source)
        )
        manifest = captured.checkpoint.manifest

        target_assignment_id = services.ids.new_assignment_id()
        _reject_self_handoff(source, target_assignment_id)

        # Written before the event so the incoming agent's briefing exists the
        # moment the handoff becomes visible.
        await services.repository.save_briefing(
            task_id,
            target_assignment_id,
            build_briefing(
                spec,
                assignment_id=target_assignment_id,
                agent_id=target_agent_id,
                predecessor=manifest,
            ),
        )

        await services.events.append(
            task_id,
            services.event_factory.handoff_completed(
                task_id,
                HandoffCompletedPayload(
                    source_assignment_id=source.assignment_id,
                    source_agent_id=source.agent_id,
                    source_final_status=AssignmentStatus.HANDED_OFF,
                    target_assignment_id=target_assignment_id,
                    target_agent_id=target_agent_id,
                    checkpoint_id=manifest.checkpoint_id,
                    reason=reason,
                    workspace_id=workspace.id if workspace else None,
                ),
            ),
        )

        final_state = await services.refresh_state(task_id)
        if workspace is not None:
            updated_workspace = final_state.workspace(workspace.id)
            if updated_workspace is not None:
                await services.workspaces.save(updated_workspace)
        updated_source = final_state.assignment(source.assignment_id)
        target = final_state.assignment(target_assignment_id)
        if updated_source is None or target is None:  # pragma: no cover - just projected
            msg = "the projection lost an assignment that was just recorded"
            raise HandoffError(msg)

        logger.debug(
            "Handed %s off to %s on task %s", source.assignment_id, target_agent_id, task_id
        )
        return HandoffResult(
            task_id=task_id,
            source=updated_source,
            target=target,
            checkpoint=captured.checkpoint,
            reason=reason,
        )


def _contribution_for(state: TaskState, source: Assignment) -> AgentCheckpointContribution | None:
    """The outgoing agent's own account of its work, if it left one.

    A real CLI has already exited by the time a handoff happens, so it cannot be
    asked anything: what it said is in its last execution. ``None`` falls back to
    asking an in-process adapter, which is the phase 2 path the fake still uses.
    """
    latest = state.latest_execution(source.assignment_id)
    if latest is None:
        return None

    detail = latest.blocked_detail or ""
    return AgentCheckpointContribution(
        agent_id=source.agent_id,
        execution_id=latest.execution_id,
        summary=latest.summary or f"Execution ended as {latest.status.value}",
        completed=[],
        pending=[detail] if detail else [],
        failed_attempts=[],
        notes=(
            f"Recorded from execution {latest.execution_id} ({latest.status.value}). "
            f"The agent's own words; verify them against the workspace."
        ),
    )


def _require_transferable(state: TaskState, task_id: str, assignment_id: str) -> Assignment:
    assignment = state.assignment(assignment_id)
    if assignment is None:
        raise AssignmentNotFoundError(
            assignment_id,
            task_id,
            tuple(item.assignment_id for item in state.assignments),
        )
    if not assignment.is_transferable:
        raise AssignmentNotTransferableError(assignment_id, assignment.status.value)
    return assignment


def _reject_self_handoff(source: Assignment, target_assignment_id: str) -> None:
    """Refuse to hand an assignment over to itself.

    A handoff always mints a fresh assignment id, so this should be
    unreachable. It is asserted anyway because the alternative - a source whose
    predecessor is itself - would be an unbreakable cycle in the projection.

    Note that handing over to the *same agent* is deliberately allowed: that is
    the quota-reset case from the product guide, where a fresh session of the
    same CLI continues the work. It is the assignment that may not repeat, not
    the agent.
    """
    if source.assignment_id == target_assignment_id:
        raise HandoffError(
            f"Assignment {source.assignment_id} cannot be handed off to itself. "
            f"This indicates a bug in identifier generation."
        )
