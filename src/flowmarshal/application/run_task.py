"""The scheduler behind ``flowmarshal run``.

It does one thing repeatedly: look at the task, work out which assignments can
legitimately start right now, start up to ``max_parallel`` of them, and look
again as soon as one finishes. There is no plan-of-record for the run itself -
the state of the task *is* the plan, which is what lets a second ``run`` pick up
exactly where the first stopped.

The loop ends when nothing is runnable. Usually that is because the finished
assignments are waiting for a human: a real agent's clean exit leaves its
assignment ``WAITING_FOR_USER``, and its dependents stay blocked until somebody
accepts it (ADR-0014). The report says so, and says which command to run.

Ctrl+C cancels every process, records each execution as interrupted, leaves the
worktrees exactly as they are, and releases the lease.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from pathlib import Path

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
from flowmarshal.domain.capabilities import HeadlessSafetyLevel
from flowmarshal.domain.invocation import AgentInvocation
from flowmarshal.domain.readiness import AssignmentReadiness, evaluate_readiness
from flowmarshal.domain.runs import ExecutionTrigger
from flowmarshal.domain.tasks import TaskState
from flowmarshal.domain.workspaces import Workspace
from flowmarshal.errors import (
    AgentNotSafeForHeadlessError,
    AssignmentNotFoundError,
    FlowMarshalError,
    WorkspaceError,
)
from flowmarshal.storage.execution_repository import ExecutionRepository

__all__ = ["PlannedRun", "RunOptions", "RunReport", "RunTaskService", "SkippedAssignment"]

logger = logging.getLogger(__name__)

#: The only statuses ``run`` starts an agent from. Everything else has already
#: had a turn and is waiting for a person to decide what happens next.
_STARTABLE: frozenset[AssignmentStatus] = frozenset(
    {AssignmentStatus.PENDING, AssignmentStatus.READY}
)


def _needs_a_decision(task_id: str, assignment: Assignment) -> SkippedAssignment:
    """Explain what the user has to do about an assignment ``run`` will not touch."""
    if assignment.status is AssignmentStatus.WAITING_FOR_USER:
        return SkippedAssignment(
            assignment=assignment,
            reason="finished a turn and is waiting to be accepted",
            suggested_command=(
                f"flowmarshal task accept-assignment {task_id} "
                f"--assignment {assignment.assignment_id}"
            ),
        )
    if assignment.status is AssignmentStatus.BLOCKED_QUOTA:
        return SkippedAssignment(
            assignment=assignment,
            reason="its agent ran out of quota",
            suggested_command=(
                f"flowmarshal handoff {task_id} "
                f"--from-assignment {assignment.assignment_id} --to-agent <other-agent>"
            ),
        )
    if assignment.status is AssignmentStatus.BLOCKED:
        return SkippedAssignment(
            assignment=assignment,
            reason="its last turn was interrupted, timed out or was refused",
            suggested_command=(
                f"flowmarshal task continue-assignment {task_id} "
                f'--assignment {assignment.assignment_id} --message "<what to do next>"'
            ),
        )
    return SkippedAssignment(
        assignment=assignment,
        reason=f"is {assignment.status.value} and will not be restarted automatically",
    )


@dataclass(frozen=True, slots=True)
class RunOptions:
    """What the user asked ``flowmarshal run`` to do."""

    max_parallel: int = 2
    assignment_id: str | None = None
    """Restrict the run to one assignment."""

    dry_run: bool = False
    models: dict[str, str] = field(default_factory=dict)
    """Per-agent model overrides, applied only where the probe allows it."""

    timeout_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class PlannedRun:
    """One execution ``--dry-run`` would have started."""

    assignment: Assignment
    agent_id: str
    workspace_path: Path | None
    workspace_id: str | None
    dependencies: tuple[str, ...]
    model: str | None
    safety_level: HeadlessSafetyLevel
    invocation: AgentInvocation | None
    prompt_characters: int
    detail: str = ""


@dataclass(frozen=True, slots=True)
class SkippedAssignment:
    """An assignment that could not be started, and why."""

    assignment: Assignment
    reason: str
    readiness: AssignmentReadiness | None = None
    suggested_command: str = ""


@dataclass(frozen=True, slots=True)
class RunReport:
    """The outcome of one ``flowmarshal run``."""

    task_id: str
    state: TaskState
    executed: tuple[ExecutionReport, ...] = ()
    planned: tuple[PlannedRun, ...] = ()
    skipped: tuple[SkippedAssignment, ...] = ()
    waiting_for_acceptance: tuple[Assignment, ...] = ()
    interrupted: bool = False
    dry_run: bool = False

    @property
    def did_work(self) -> bool:
        """True when at least one process was started."""
        return bool(self.executed)

    @property
    def needs_attention(self) -> tuple[ExecutionReport, ...]:
        """Executions a human has to look at before work continues."""
        return tuple(item for item in self.executed if item.needs_attention)


class RunTaskService:
    """Drives a task's approved assignments to the point where a human is needed."""

    __slots__ = (
        "_capabilities",
        "_executions",
        "_prompts",
        "_services",
        "_settings",
        "_supervisor",
        "_workspaces",
    )

    def __init__(
        self,
        services: TaskServices,
        executions: ExecutionRepository,
        capabilities: AgentCapabilityService,
        supervisor: AgentExecutionSupervisor,
        *,
        settings: ExecutionSettings | None = None,
        prompts: ExecutionPromptBuilder | None = None,
    ) -> None:
        self._services = services
        self._executions = executions
        self._capabilities = capabilities
        self._supervisor = supervisor
        self._settings = settings or ExecutionSettings()
        self._prompts = prompts or ExecutionPromptBuilder()
        self._workspaces = PrepareWorkspaceService(services, paths=services.workspace_paths)

    async def execute(self, task_id: str, options: RunOptions | None = None) -> RunReport:
        """Run everything that can run, then explain what is left.

        Raises:
            TaskNotFoundError: The task does not exist.
            AssignmentNotFoundError: ``--assignment`` names something else.
        """
        resolved = options or RunOptions()
        await self._services.repository.load_spec(task_id)
        state = await self._services.project(task_id)

        if resolved.assignment_id and state.assignment(resolved.assignment_id) is None:
            raise AssignmentNotFoundError(
                resolved.assignment_id,
                task_id,
                tuple(item.assignment_id for item in state.assignments),
            )

        if resolved.dry_run:
            return await self._dry_run(task_id, resolved)

        return await self._run(task_id, resolved)

    # ------------------------------------------------------------------ #

    async def _run(self, task_id: str, options: RunOptions) -> RunReport:
        executed: list[ExecutionReport] = []
        skipped: dict[str, SkippedAssignment] = {}
        in_flight: dict[asyncio.Task[ExecutionReport], str] = {}
        interrupted = False

        try:
            while True:
                state = await self._services.project(task_id)
                # Assignments already launched are excluded explicitly rather
                # than by their projected status: a task created a moment ago
                # has not reached its first await, so it has recorded nothing
                # yet and would otherwise be launched a second time.
                candidates = self._candidates(state, options, skipped, set(in_flight.values()))

                while candidates and len(in_flight) < options.max_parallel:
                    assignment = candidates.pop(0)
                    launched = await self._launch(task_id, assignment, options, skipped)
                    if launched is not None:
                        in_flight[asyncio.ensure_future(launched)] = assignment.assignment_id

                if not in_flight:
                    break

                done, _ = await asyncio.wait(in_flight, return_when=asyncio.FIRST_COMPLETED)
                for finished in done:
                    in_flight.pop(finished, None)
                    report = finished.result()
                    executed.append(report)
                    logger.debug(
                        "Execution %s ended as %s",
                        report.record.execution_id,
                        report.record.status,
                    )
        except asyncio.CancelledError:
            interrupted = True
            executed.extend(await self._cancel_all(set(in_flight)))
            logger.info("Run of %s was interrupted by the user", task_id)

        state = await self._services.project(task_id)
        return RunReport(
            task_id=task_id,
            state=state,
            executed=tuple(executed),
            skipped=tuple(skipped.values()),
            waiting_for_acceptance=self._waiting(state),
            interrupted=interrupted,
        )

    async def _cancel_all(
        self, running: set[asyncio.Task[ExecutionReport]]
    ) -> list[ExecutionReport]:
        """Stop every live execution, and wait until each has recorded itself.

        The waiting is the delicate part. This runs *while the run itself is
        being cancelled*, so an ordinary ``await`` here can be interrupted by a
        second cancellation and leave a supervisor half-way through its
        bookkeeping - which is exactly how an execution ends up stuck at
        RUNNING. So the wait is retried, suppressing further cancellations,
        until every child is genuinely done.
        """
        if not running:
            return []

        for task in running:
            task.cancel()

        while any(not task.done() for task in running):
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait(running)

        return []

    def _candidates(
        self,
        state: TaskState,
        options: RunOptions,
        skipped: dict[str, SkippedAssignment],
        in_flight: set[str] | None = None,
    ) -> list[Assignment]:
        """Assignments that may be started right now, in declaration order."""
        lookup = {item.assignment_id: item for item in state.assignments}
        started = in_flight or set()
        candidates: list[Assignment] = []

        for assignment in state.assignments:
            if options.assignment_id and assignment.assignment_id != options.assignment_id:
                continue
            if assignment.assignment_id in skipped or assignment.assignment_id in started:
                continue
            if assignment.status in {AssignmentStatus.RUNNING, AssignmentStatus.COMPLETED}:
                continue

            # An assignment that already had its turn is never restarted
            # automatically. Whether it finished cleanly, ran out of quota or
            # failed, what happens next is a decision: accept it, continue it,
            # or hand it to another agent. Retrying on its own would either
            # spend quota in a loop or overwrite work waiting to be reviewed.
            if assignment.status not in _STARTABLE:
                skipped.setdefault(
                    assignment.assignment_id,
                    _needs_a_decision(state.task_id, assignment),
                )
                continue

            report = evaluate_readiness(assignment, lookup)
            if report.readiness in {
                AssignmentReadiness.READY_TO_START,
                AssignmentReadiness.NOT_PREPARED,
            }:
                candidates.append(assignment)
            elif report.readiness is AssignmentReadiness.WAITING_FOR_DEPENDENCIES:
                skipped.setdefault(
                    assignment.assignment_id,
                    SkippedAssignment(
                        assignment=assignment,
                        reason=(
                            "waiting for "
                            + ", ".join(
                                f"{item} ({status})" for item, status in report.pending_dependencies
                            )
                        ),
                        readiness=report.readiness,
                    ),
                )
        return candidates

    async def _launch(
        self,
        task_id: str,
        assignment: Assignment,
        options: RunOptions,
        skipped: dict[str, SkippedAssignment],
    ) -> asyncio.Future[ExecutionReport] | None:
        """Prepare what is missing and start one agent, or record why not.

        Capabilities are checked *before* a worktree is created: preparing one
        for an agent that cannot be driven would leave a branch behind for work
        that never starts.
        """
        try:
            observed = await self._capabilities.probe(assignment.agent_id)
            if not observed.can_execute:
                raise AgentNotSafeForHeadlessError(
                    assignment.agent_id,
                    observed.safety_level.value,
                    "; ".join(observed.notes) or "no bounded headless write mode was found",
                )
        except FlowMarshalError as exc:
            skipped[assignment.assignment_id] = SkippedAssignment(
                assignment=assignment,
                reason=str(exc).splitlines()[0],
                suggested_command=(
                    f"flowmarshal handoff {task_id} "
                    f"--from-assignment {assignment.assignment_id} --to-agent <other-agent>"
                ),
            )
            return None

        try:
            workspace = await self._ensure_workspace(task_id, assignment)
        except (WorkspaceError, FlowMarshalError) as exc:
            skipped[assignment.assignment_id] = SkippedAssignment(
                assignment=assignment, reason=str(exc)
            )
            return None

        try:
            request = await self._build_request(task_id, assignment, options, workspace)
        except AgentNotSafeForHeadlessError as exc:
            skipped[assignment.assignment_id] = SkippedAssignment(
                assignment=assignment,
                reason=str(exc).splitlines()[0],
                suggested_command=(
                    f"flowmarshal handoff {task_id} "
                    f"--from-assignment {assignment.assignment_id} --to-agent <other-agent>"
                ),
            )
            return None
        except FlowMarshalError as exc:
            skipped[assignment.assignment_id] = SkippedAssignment(
                assignment=assignment, reason=str(exc).splitlines()[0]
            )
            return None

        return asyncio.ensure_future(self._supervisor.run(request))

    async def _ensure_workspace(self, task_id: str, assignment: Assignment) -> Workspace:
        """Give an assignment a worktree if it has none yet.

        Preparation is deliberately part of running: an approved plan leaves
        every assignment PENDING, and asking the user to prepare four worktrees
        by hand before ``run`` does anything would be busywork.
        """
        state = await self._services.project(task_id)
        workspace = state.workspace_for(assignment.assignment_id)
        if workspace is not None and not workspace.is_removed:
            return workspace

        prepared = await self._workspaces.execute(task_id, assignment_id=assignment.assignment_id)
        return prepared.workspace

    async def _build_request(
        self,
        task_id: str,
        assignment: Assignment,
        options: RunOptions,
        workspace: Workspace,
    ) -> ExecutionRequest:
        state = await self._services.project(task_id)
        current = state.assignment(assignment.assignment_id) or assignment
        context = await build_prompt_context(
            self._services,
            task_id,
            current,
            trigger=ExecutionTrigger.RUN,
        )
        prompt = self._prompts.build(context)

        live = state.workspace_for(current.assignment_id) or workspace
        return ExecutionRequest(
            task_id=task_id,
            assignment_id=current.assignment_id,
            agent_id=current.agent_id,
            prompt=prompt,
            workspace_path=context.workspace_path,
            workspace_id=live.id,
            trigger=ExecutionTrigger.RUN,
            model=options.models.get(current.agent_id),
            timeout_seconds=options.timeout_seconds or self._settings.default_timeout_seconds,
            base_commit=live.base_commit,
        )

    async def _dry_run(self, task_id: str, options: RunOptions) -> RunReport:
        """Say what would happen. No process, no workspace, no event."""
        state = await self._services.project(task_id)
        skipped: dict[str, SkippedAssignment] = {}
        candidates = self._candidates(state, options, skipped)
        planned: list[PlannedRun] = []

        for assignment in candidates:
            workspace = state.workspace_for(assignment.assignment_id)
            context = await build_prompt_context(
                self._services, task_id, assignment, trigger=ExecutionTrigger.RUN
            )
            prompt = self._prompts.build(context)

            invocation: AgentInvocation | None = None
            detail = ""
            safety = HeadlessSafetyLevel.UNAVAILABLE
            try:
                observed = await self._capabilities.probe(assignment.agent_id)
                safety = observed.safety_level
                invocation = await self._supervisor.build_invocation(
                    ExecutionRequest(
                        task_id=task_id,
                        assignment_id=assignment.assignment_id,
                        agent_id=assignment.agent_id,
                        prompt=prompt,
                        workspace_path=context.workspace_path,
                        model=options.models.get(assignment.agent_id),
                        timeout_seconds=options.timeout_seconds,
                    )
                )
            except FlowMarshalError as exc:
                detail = str(exc).splitlines()[0]

            planned.append(
                PlannedRun(
                    assignment=assignment,
                    agent_id=assignment.agent_id,
                    workspace_path=workspace.worktree_path if workspace else None,
                    workspace_id=workspace.id if workspace else None,
                    dependencies=tuple(assignment.depends_on),
                    model=options.models.get(assignment.agent_id),
                    safety_level=safety,
                    invocation=invocation,
                    prompt_characters=len(prompt),
                    detail=detail,
                )
            )

        return RunReport(
            task_id=task_id,
            state=state,
            planned=tuple(planned),
            skipped=tuple(skipped.values()),
            waiting_for_acceptance=self._waiting(state),
            dry_run=True,
        )

    @staticmethod
    def _waiting(state: TaskState) -> tuple[Assignment, ...]:
        return tuple(
            item for item in state.assignments if item.status is AssignmentStatus.WAITING_FOR_USER
        )
