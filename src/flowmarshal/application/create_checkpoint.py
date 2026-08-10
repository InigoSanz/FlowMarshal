"""Use case: capture a checkpoint."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from flowmarshal.application.dependencies import TaskServices
from flowmarshal.application.executions import execution_from_assignment
from flowmarshal.application.git_evidence import GitEvidenceCollector
from flowmarshal.domain.assignments import Assignment
from flowmarshal.domain.checkpoints import (
    STAGED_PATCH_FILENAME,
    WORKING_PATCH_FILENAME,
    AgentCheckpointContribution,
    Checkpoint,
    CheckpointManifest,
    VerificationEvidence,
)
from flowmarshal.domain.events import CheckpointCreatedPayload
from flowmarshal.domain.tasks import TaskSpec, TaskState
from flowmarshal.domain.workspaces import Workspace
from flowmarshal.errors import (
    AssignmentNotFoundError,
    AssignmentNotTransferableError,
    CheckpointError,
)

__all__ = ["CapturedCheckpoint", "CreateCheckpointService"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CapturedCheckpoint:
    """A written checkpoint and the state that followed it."""

    checkpoint: Checkpoint
    state: TaskState


class CreateCheckpointService:
    """Combines the agent's account with Git's, then records the result.

    The event is appended **last**, and only once the manifest and its patches
    are safely on disk. A ``CHECKPOINT_CREATED`` pointing at a directory that
    does not exist would corrupt every later handoff.
    """

    __slots__ = ("_collector", "_services")

    def __init__(self, services: TaskServices) -> None:
        self._services = services
        self._collector = GitEvidenceCollector(services.git)

    async def execute(self, task_id: str, assignment_id: str) -> CapturedCheckpoint:
        """Capture a checkpoint for one assignment.

        Raises:
            TaskNotFoundError: The task does not exist.
            AssignmentNotFoundError: The assignment does not belong to the task.
            AssignmentNotTransferableError: The assignment is already terminal.
            AgentNotExecutableError: Its agent cannot be driven in this phase.
            CheckpointError: Git or the filesystem failed. Nothing is recorded.
        """
        services = self._services
        spec = await services.repository.load_spec(task_id)
        state = await services.project(task_id)
        assignment = _require_assignment(state, task_id, assignment_id)
        workspace = state.workspace_for(assignment_id)

        if workspace is not None and workspace.is_removed:
            raise CheckpointError(
                f"The workspace of assignment {assignment_id} ({workspace.id}) has been "
                f"removed, so there is nothing left to capture evidence from."
            )

        return await self.capture(spec, assignment, workspace=workspace)

    async def capture(
        self,
        spec: TaskSpec,
        assignment: Assignment,
        *,
        workspace: Workspace | None = None,
        contribution: AgentCheckpointContribution | None = None,
    ) -> CapturedCheckpoint:
        """Capture a checkpoint for an assignment that has already been validated.

        Shared with the handoff use case so both produce byte-identical
        checkpoints from the same code path.

        Evidence comes from the assignment's **worktree**, not from the main
        checkout: capturing the user's own working tree would describe the wrong
        changes entirely. Assignments created before phase 3 have no workspace
        and still fall back to the repository root.

        ``contribution`` is what the agent says it did. An in-process agent is
        asked directly; a managed CLI has already said it, in the final envelope
        of its last execution, so phase 5 passes that in rather than asking a
        process that has since exited.
        """
        services = self._services
        source = workspace.worktree_path if workspace else spec.repository.root

        if contribution is None:
            adapter = services.executable_agent(assignment.agent_id)
            contribution = await adapter.create_checkpoint_contribution(
                execution_from_assignment(assignment, source)
            )
        captured = await self._collector.collect(source)

        manifest = CheckpointManifest(
            checkpoint_id=services.ids.new_checkpoint_id(),
            task_id=spec.id,
            assignment_id=assignment.assignment_id,
            agent_id=assignment.agent_id,
            created_at=services.clock.now(),
            workspace_id=workspace.id if workspace else None,
            worktree_path=workspace.worktree_path if workspace else None,
            branch_name=workspace.branch_name if workspace else None,
            git=captured.evidence,
            contribution=contribution,
            verification=VerificationEvidence(),
            working_patch=WORKING_PATCH_FILENAME if captured.working_patch else None,
            staged_patch=STAGED_PATCH_FILENAME if captured.staged_patch else None,
        )

        checkpoint = await services.checkpoints.save(
            manifest,
            working_patch=captured.working_patch,
            staged_patch=captured.staged_patch,
        )

        await services.events.append(
            spec.id,
            services.event_factory.checkpoint_created(
                spec.id,
                CheckpointCreatedPayload(
                    checkpoint_id=manifest.checkpoint_id,
                    assignment_id=assignment.assignment_id,
                    agent_id=assignment.agent_id,
                    branch=captured.evidence.branch,
                    head_commit=captured.evidence.head_commit,
                    is_dirty=captured.evidence.is_dirty,
                    changed_files=len(captured.evidence.changes),
                ),
            ),
        )

        state = await services.refresh_state(spec.id)
        logger.debug("Captured checkpoint %s at %s", manifest.checkpoint_id, checkpoint.directory)
        return CapturedCheckpoint(checkpoint=checkpoint, state=state)


def _require_assignment(state: TaskState, task_id: str, assignment_id: str) -> Assignment:
    assignment = state.assignment(assignment_id)
    if assignment is None:
        raise AssignmentNotFoundError(
            assignment_id,
            task_id,
            tuple(item.assignment_id for item in state.assignments),
        )
    if assignment.is_terminal:
        raise AssignmentNotTransferableError(assignment_id, assignment.status.value)
    return assignment
