"""Use case: start an assignment under an agent."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from flowmarshal.application.briefing import build_briefing
from flowmarshal.application.create_assignment import CreateAssignmentService
from flowmarshal.application.dependencies import TaskServices
from flowmarshal.application.prepare_workspace import PrepareWorkspaceService
from flowmarshal.domain.assignments import Assignment, AssignmentStatus
from flowmarshal.domain.branch_policy import BranchNamePolicy
from flowmarshal.domain.events import AssignmentStartedPayload, TaskStatusChangedPayload
from flowmarshal.domain.execution import AgentExecution, AgentExecutionRequest
from flowmarshal.domain.readiness import AssignmentReadiness, evaluate_readiness
from flowmarshal.domain.tasks import TaskState, TaskStatus
from flowmarshal.domain.workspaces import Workspace
from flowmarshal.errors import (
    AssignmentNotFoundError,
    AssignmentNotReadyError,
    AssignmentNotTransferableError,
    WorkspaceError,
)
from flowmarshal.storage.workspace_paths import WorkspacePathPolicy

__all__ = ["StartAssignmentService", "StartedAssignment"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class StartedAssignment:
    """Result of starting an assignment."""

    assignment: Assignment
    execution: AgentExecution
    state: TaskState
    briefing_path: Path
    workspace: Workspace | None

    @property
    def workspace_path(self) -> Path:
        """Directory the agent is working in."""
        return self.workspace.worktree_path if self.workspace else self.execution.workspace


class StartAssignmentService:
    """Starts an agent inside its workspace, then records that it started.

    Order matters: the agent is started first, so a failure to launch it leaves
    no ``ASSIGNMENT_STARTED`` behind claiming otherwise.
    """

    __slots__ = ("_assignments", "_branches", "_paths", "_services")

    def __init__(
        self,
        services: TaskServices,
        *,
        paths: WorkspacePathPolicy | None = None,
        branches: BranchNamePolicy | None = None,
    ) -> None:
        self._services = services
        self._paths = paths or services.workspace_paths
        self._branches = branches or BranchNamePolicy()
        self._assignments = CreateAssignmentService(services)

    async def execute(self, task_id: str, agent_id: str) -> StartedAssignment:
        """Create an assignment, prepare its workspace and start it.

        The convenience path kept from phase 2. It is now three explicit steps
        underneath - ``task assign``, ``workspace prepare``, ``task start
        --assignment`` - which can also be run one at a time.

        Raises:
            TaskNotFoundError: The task does not exist.
            UnknownAgentError: The agent is not registered.
            AgentNotExecutableError: The agent cannot be run in this phase.
            WorkspaceError: The worktree could not be prepared. The assignment
                stays PENDING and the message says how to retry.
        """
        assignment = await self._assignments.execute(task_id, agent_id)

        try:
            await PrepareWorkspaceService(
                self._services, paths=self._paths, branches=self._branches
            ).execute(task_id, assignment_id=assignment.assignment_id)
        except WorkspaceError as exc:
            # The assignment survives as PENDING: it is a real declaration, and
            # discarding it would lose the fact that the work was intended.
            raise WorkspaceError(
                f"{exc}\n"
                f"Assignment {assignment.assignment_id} was created and is still PENDING. "
                f"Retry with 'flowmarshal workspace prepare {task_id} "
                f"--assignment {assignment.assignment_id}' once the problem is resolved."
            ) from exc

        return await self.start_existing(task_id, assignment.assignment_id)

    async def start_existing(self, task_id: str, assignment_id: str) -> StartedAssignment:
        """Start an assignment whose workspace is already prepared.

        Raises:
            TaskNotFoundError: The task does not exist.
            AssignmentNotFoundError: The assignment does not belong to the task.
            AssignmentNotTransferableError: It has already reached a terminal status.
            WorkspaceError: It has no usable workspace yet.
            AgentExecutionError: The agent refused to start.
        """
        services = self._services
        spec = await services.repository.load_spec(task_id)
        state = await services.project(task_id)

        assignment = state.assignment(assignment_id)
        if assignment is None:
            raise AssignmentNotFoundError(
                assignment_id, task_id, tuple(item.assignment_id for item in state.assignments)
            )
        if assignment.is_terminal:
            raise AssignmentNotTransferableError(assignment_id, assignment.status.value)
        if assignment.status is AssignmentStatus.RUNNING:
            raise WorkspaceError(
                f"Assignment {assignment_id} is already RUNNING. Create a handoff if another "
                f"session should take over."
            )

        # A planned assignment waits for its dependencies. The workspace may be
        # prepared beforehand; starting the agent may not.
        report = evaluate_readiness(
            assignment, {item.assignment_id: item for item in state.assignments}
        )
        if report.readiness is AssignmentReadiness.WAITING_FOR_DEPENDENCIES:
            raise AssignmentNotReadyError(assignment_id, report.pending_dependencies)

        workspace = self._require_workspace(state, task_id, assignment)
        adapter = services.executable_agent(assignment.agent_id)

        execution_id = services.ids.new_execution_id()
        briefing = build_briefing(spec, assignment_id=assignment_id, agent_id=assignment.agent_id)
        briefing_path = await services.repository.save_briefing(task_id, execution_id, briefing)

        execution = await adapter.start(
            AgentExecutionRequest(
                task_id=task_id,
                assignment_id=assignment_id,
                execution_id=execution_id,
                agent_id=assignment.agent_id,
                # The isolated worktree, never the user's checkout.
                workspace=workspace.worktree_path if workspace else spec.repository.root,
                briefing=briefing,
            )
        )

        await self._ensure_task_active(state)
        await services.events.append(
            task_id,
            services.event_factory.assignment_started(
                task_id,
                AssignmentStartedPayload(
                    assignment_id=assignment_id,
                    agent_id=assignment.agent_id,
                    execution_id=execution_id,
                    workspace_id=workspace.id if workspace else None,
                ),
            ),
        )

        refreshed = await services.refresh_state(task_id)
        started = refreshed.assignment(assignment_id)
        if started is None:  # pragma: no cover - the projector just updated it
            raise AssignmentNotFoundError(assignment_id, task_id, ())

        logger.debug(
            "Started assignment %s in %s",
            assignment_id,
            workspace.worktree_path if workspace else spec.repository.root,
        )
        return StartedAssignment(
            assignment=started,
            execution=execution,
            state=refreshed,
            briefing_path=briefing_path,
            workspace=refreshed.workspace(workspace.id) if workspace else None,
        )

    def _require_workspace(
        self, state: TaskState, task_id: str, assignment: Assignment
    ) -> Workspace | None:
        """Return the assignment's workspace, refusing to start without one.

        Phase 2 assignments have no workspace and are allowed to keep running
        in the main checkout; anything created since must be isolated.
        """
        if assignment.workspace_id is None:
            if assignment.status is AssignmentStatus.PENDING:
                raise WorkspaceError(
                    f"Assignment {assignment.assignment_id} has no workspace yet. Run "
                    f"'flowmarshal workspace prepare {task_id} "
                    f"--assignment {assignment.assignment_id}' first."
                )
            return None

        workspace = state.workspace(assignment.workspace_id)
        if workspace is None or workspace.is_removed:
            raise WorkspaceError(
                f"The workspace of assignment {assignment.assignment_id} "
                f"({assignment.workspace_id}) is gone. Prepare a new one, or reconcile the "
                f"task with 'flowmarshal workspace reconcile {task_id} --check'."
            )
        return workspace

    async def _ensure_task_active(self, state: TaskState) -> None:
        """Record the CREATED -> ACTIVE transition, once per task.

        The projector refuses ``ASSIGNMENT_STARTED`` on a task that is not
        ACTIVE, so this event is load-bearing rather than decorative, and it is
        appended first for exactly that reason.
        """
        if state.status is not TaskStatus.CREATED:
            return

        services = self._services
        await services.events.append(
            state.task_id,
            services.event_factory.task_status_changed(
                state.task_id,
                TaskStatusChangedPayload(
                    previous=TaskStatus.CREATED,
                    current=TaskStatus.ACTIVE,
                    reason="First assignment started",
                ),
            ),
        )
