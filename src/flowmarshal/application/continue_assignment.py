"""Use case: another turn on the same assignment.

Not a handoff. A handoff changes *who* is doing the work and creates a new
assignment; a continuation is the same agent on the same assignment, taking
another turn - because it asked a question, hit a wall, or the developer wants
something done differently (ADR-0014).

When the provider can resume its own session, FlowMarshal resumes it: the agent
keeps everything it already worked out. When it cannot, the next turn starts
fresh with the task, the current Git state, the last checkpoint and the
developer's message - which is worse, but honest, and never involves reading a
provider's private session storage.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from flowmarshal.application.capabilities import AgentCapabilityService
from flowmarshal.application.dependencies import TaskServices
from flowmarshal.application.execution_prompt import ExecutionPromptBuilder
from flowmarshal.application.prepare_workspace import PrepareWorkspaceService
from flowmarshal.application.prompt_context import build_prompt_context
from flowmarshal.application.supervisor import (
    AgentExecutionSupervisor,
    ExecutionReport,
    ExecutionRequest,
)
from flowmarshal.config.models import ExecutionSettings
from flowmarshal.domain.assignments import Assignment, AssignmentStatus
from flowmarshal.domain.runs import ExecutionTrigger
from flowmarshal.domain.tasks import TaskState
from flowmarshal.domain.workspaces import Workspace
from flowmarshal.errors import AssignmentNotFoundError, AssignmentNotTransferableError

__all__ = ["ContinuationOutcome", "ContinueAssignmentService"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ContinuationOutcome:
    """The result of another turn."""

    report: ExecutionReport
    resumed_session_id: str | None
    """The provider session that was continued, when one was."""

    @property
    def started_new_session(self) -> bool:
        """True when the agent had to be told everything again."""
        return self.resumed_session_id is None


class ContinueAssignmentService:
    """Starts one more execution against an assignment that already has some."""

    __slots__ = ("_capabilities", "_prompts", "_services", "_settings", "_supervisor")

    def __init__(
        self,
        services: TaskServices,
        capabilities: AgentCapabilityService,
        supervisor: AgentExecutionSupervisor,
        *,
        settings: ExecutionSettings | None = None,
        prompts: ExecutionPromptBuilder | None = None,
    ) -> None:
        self._services = services
        self._capabilities = capabilities
        self._supervisor = supervisor
        self._settings = settings or ExecutionSettings()
        self._prompts = prompts or ExecutionPromptBuilder()

    async def execute(
        self,
        task_id: str,
        assignment_id: str,
        *,
        message: str,
        model: str | None = None,
        timeout_seconds: float | None = None,
    ) -> ContinuationOutcome:
        """Take another turn on this assignment.

        Raises:
            AssignmentNotFoundError: The assignment does not belong to the task.
            AssignmentNotTransferableError: It is already terminal.
            AgentNotSafeForHeadlessError: Its agent cannot be driven headlessly.
        """
        services = self._services
        await services.repository.load_spec(task_id)
        state = await services.project(task_id)

        assignment = state.assignment(assignment_id)
        if assignment is None:
            raise AssignmentNotFoundError(
                assignment_id, task_id, tuple(item.assignment_id for item in state.assignments)
            )
        if assignment.is_terminal:
            raise AssignmentNotTransferableError(assignment_id, assignment.status.value)
        if assignment.status is AssignmentStatus.RUNNING:
            raise AssignmentNotTransferableError(assignment_id, assignment.status.value)

        workspace = await self._workspace(task_id, assignment)
        session = await self._resumable_session(state, assignment)

        context = await build_prompt_context(
            services,
            task_id,
            assignment,
            trigger=ExecutionTrigger.CONTINUE,
            user_message=message,
        )
        report = await self._supervisor.run(
            ExecutionRequest(
                task_id=task_id,
                assignment_id=assignment_id,
                agent_id=assignment.agent_id,
                prompt=self._prompts.build(context),
                workspace_path=context.workspace_path,
                workspace_id=workspace.id,
                trigger=ExecutionTrigger.CONTINUE,
                model=model,
                resume_session_id=session,
                timeout_seconds=timeout_seconds or self._settings.default_timeout_seconds,
                base_commit=workspace.base_commit,
            )
        )
        return ContinuationOutcome(report=report, resumed_session_id=session)

    async def _workspace(self, task_id: str, assignment: Assignment) -> Workspace:
        """The assignment's worktree, prepared if it somehow has none."""
        state = await self._services.project(task_id)
        workspace = state.workspace_for(assignment.assignment_id)
        if workspace is not None and not workspace.is_removed:
            return workspace

        prepared = await PrepareWorkspaceService(
            self._services, paths=self._services.workspace_paths
        ).execute(task_id, assignment_id=assignment.assignment_id)
        return prepared.workspace

    async def _resumable_session(self, state: TaskState, assignment: Assignment) -> str | None:
        """The provider session to continue, if the provider supports resuming.

        Only ever a session id the CLI itself printed, and only when the probe
        says this build can resume one.
        """
        session_id = state.last_session_for(assignment.assignment_id)
        if not session_id:
            return None

        observed = await self._capabilities.probe(assignment.agent_id)
        if not observed.session_resume.support.is_supported:
            logger.info(
                "Not resuming session %s: the installed %s CLI does not document resuming",
                session_id,
                assignment.agent_id,
            )
            return None
        return str(session_id)
