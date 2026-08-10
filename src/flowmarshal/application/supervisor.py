"""Running one agent, from invocation to recorded outcome.

The supervisor is the only place that turns an assignment into a process. It
builds the invocation through the adapter, launches it through ``ProcessRunner``,
streams the output into the execution's own logs, classifies how it ended,
checks what it changed, and records all of that.

What it deliberately does **not** do is decide that an assignment is finished. A
process exiting cleanly means the turn is over, nothing more (ADR-0014). The
assignment lands in ``WAITING_FOR_USER`` and a human accepts it, until phase 7
brings verification.

Ordering, and why: the ``AGENT_EXECUTION_STARTED`` event is written *before* the
process is launched. A launch that then fails leaves an execution recorded as
started and immediately finished - honest and easy to read. The opposite order
would let a crash between launch and event leave an agent running that nothing
knows about.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

from flowmarshal.application.capabilities import AgentCapabilityService, require_agent
from flowmarshal.application.dependencies import TaskServices
from flowmarshal.application.scope_check import ScopeChecker
from flowmarshal.config.models import ExecutionSettings
from flowmarshal.domain.agent_events import AgentStreamParser, ParsedStream
from flowmarshal.domain.capabilities import StructuredOutputFormat
from flowmarshal.domain.events import (
    AgentExecutionBlockedPayload,
    AgentExecutionFinishedPayload,
    AgentExecutionStartedPayload,
    TaskStatusChangedPayload,
)
from flowmarshal.domain.invocation import AgentInvocation
from flowmarshal.domain.managed import Classification, classify_outcome
from flowmarshal.domain.process import (
    ProcessOutcome,
    ProcessRequest,
    ProcessResult,
    ProcessRunner,
    ProcessStreamSink,
)
from flowmarshal.domain.redaction import RedactionPolicy
from flowmarshal.domain.runs import (
    AgentSessionReference,
    ExecutionOutcome,
    ExecutionRecord,
    ExecutionStatus,
    ExecutionTrigger,
)
from flowmarshal.domain.scope import ScopeReport
from flowmarshal.domain.tasks import TaskState, TaskStatus
from flowmarshal.errors import AssignmentNotFoundError, FlowMarshalError
from flowmarshal.storage.execution_repository import ExecutionLogWriter, ExecutionRepository

__all__ = ["AgentExecutionSupervisor", "ExecutionReport", "ExecutionRequest"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ExecutionRequest:
    """Everything needed to launch one turn."""

    task_id: str
    assignment_id: str
    agent_id: str
    prompt: str
    workspace_path: Path
    workspace_id: str | None = None
    trigger: ExecutionTrigger = ExecutionTrigger.RUN
    model: str | None = None
    resume_session_id: str | None = None
    timeout_seconds: float | None = None
    base_commit: str | None = None
    """Commit the worktree started from, used to notice agent commits."""


@dataclass(frozen=True, slots=True)
class ExecutionReport:
    """What one execution produced."""

    record: ExecutionRecord
    classification: Classification
    stream: ParsedStream
    scope: ScopeReport | None
    state: TaskState
    invocation: AgentInvocation
    logs_dir: Path
    extra_notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def succeeded(self) -> bool:
        """True when the turn finished cleanly."""
        return self.classification.is_success

    @property
    def needs_attention(self) -> bool:
        """True when a human has to do something before work continues."""
        return not self.succeeded or (self.scope is not None and self.scope.requires_confirmation)


class _StreamSink(ProcessStreamSink):
    """Feeds the parser and the log files as output arrives."""

    __slots__ = ("_logs", "_parser", "_process_id")

    def __init__(self, parser: AgentStreamParser, logs: ExecutionLogWriter) -> None:
        self._parser = parser
        self._logs = logs
        self._process_id: int | None = None

    @property
    def process_id(self) -> int | None:
        """The OS process id, once the runner reported one."""
        return self._process_id

    def on_started(self, process_id: int | None) -> None:
        self._process_id = process_id

    def on_stdout_line(self, line: str) -> None:
        self._logs.write_stdout(line)
        for event in self._parser.feed_stdout(line):
            self._logs.write_event(event)

    def on_stderr_line(self, line: str) -> None:
        self._logs.write_stderr(line)
        for event in self._parser.feed_stderr(line):
            self._logs.write_event(event)


class AgentExecutionSupervisor:
    """Launches agents, watches them, and records what happened."""

    __slots__ = (
        "_capabilities",
        "_executions",
        "_policy",
        "_runner",
        "_scope",
        "_services",
        "_settings",
    )

    def __init__(
        self,
        services: TaskServices,
        executions: ExecutionRepository,
        capabilities: AgentCapabilityService,
        runner: ProcessRunner,
        *,
        settings: ExecutionSettings | None = None,
        policy: RedactionPolicy | None = None,
    ) -> None:
        self._services = services
        self._executions = executions
        self._capabilities = capabilities
        self._runner = runner
        self._settings = settings or ExecutionSettings()
        self._policy = policy or RedactionPolicy()
        self._scope = ScopeChecker(services.git)

    async def build_invocation(self, request: ExecutionRequest) -> AgentInvocation:
        """Decide the exact call without making it. What ``--dry-run`` shows.

        Raises:
            UnknownAgentError: The agent is not configured.
            AgentNotSafeForHeadlessError: Its observed capabilities do not allow
                a bounded headless write mode.
            PromptTooLargeError: The prompt cannot be delivered safely.
        """
        adapter = require_agent(self._services.registry, request.agent_id)
        observed = await self._capabilities.probe(request.agent_id)
        return adapter.build_execution(
            capabilities=observed,
            prompt=request.prompt,
            workspace=request.workspace_path,
            timeout_seconds=request.timeout_seconds or self._settings.default_timeout_seconds,
            model=request.model,
            resume_session_id=request.resume_session_id,
        )

    async def run(self, request: ExecutionRequest) -> ExecutionReport:
        """Run one turn and record it.

        Raises:
            AssignmentNotFoundError: The assignment does not belong to the task.
            AgentNotSafeForHeadlessError: The agent cannot be driven headlessly.
            asyncio.CancelledError: Ctrl+C. The process tree is terminated and
                the execution is recorded as interrupted before it propagates.
        """
        services = self._services
        adapter = require_agent(services.registry, request.agent_id)
        observed = await self._capabilities.probe(request.agent_id)
        invocation = await self.build_invocation(request)

        state = await services.project(request.task_id)
        assignment = state.assignment(request.assignment_id)
        if assignment is None:
            raise AssignmentNotFoundError(
                request.assignment_id,
                request.task_id,
                tuple(item.assignment_id for item in state.assignments),
            )

        execution_id = services.ids.new_execution_id()
        await services.repository.save_briefing(request.task_id, execution_id, request.prompt)

        record = self._initial_record(request, invocation, execution_id)
        await self._executions.save(record)

        # Everything from the ``started`` event onwards is inside one guarded
        # region, including the event itself. An execution the log opens and
        # never closes is indistinguishable from a crashed one, and a Ctrl+C
        # landing in the gap between "started" and "launched" is precisely when
        # that happens.
        started = time.monotonic()
        closed = False
        opened = False
        sink: _StreamSink | None = None

        try:
            await self._append_started(request, record, invocation)
            # Set before the projection is refreshed, not after: refreshing is a
            # cache update, and a cancellation landing in it must not make
            # FlowMarshal forget that the execution was already opened.
            opened = True
            await self._services.refresh_state(request.task_id)

            parser = adapter.parser(observed)
            logs = self._executions.open_logs(
                request.task_id,
                execution_id,
                limit_bytes=self._settings.log_max_bytes,
                policy=self._policy,
            )
            sink = _StreamSink(parser, logs)
            cancelled = False

            try:
                result = await self._runner.stream(self._process_request(invocation), sink)
            except asyncio.CancelledError:
                cancelled = True
                result = _interrupted_result(invocation)
                logger.info("Execution %s was interrupted", execution_id)
            finally:
                logs.close()

            stream = parser.finish()
            classification = classify_outcome(
                exit_code=result.exit_code,
                process_outcome=result.outcome,
                stream=stream,
                evidence=adapter.outcome_evidence(),
                expected_structured=(
                    invocation.structured_output is not StructuredOutputFormat.NONE
                ),
                cancelled=cancelled,
            )

            scope = await self._scope_report(request, execution_id, cancelled)
            finished = self._finish_record(
                record,
                invocation=invocation,
                result=result,
                stream=stream,
                classification=classification,
                logs=logs,
                duration=time.monotonic() - started,
                process_id=sink.process_id,
            )

            await self._executions.save(finished)
            await self._executions.save_result(
                execution_id, request.task_id, self._result_document(finished, stream, scope)
            )
            refreshed = await self._append_finished(request, finished, scope)
            closed = True

            if cancelled:
                # Recorded first, re-raised second: the user's Ctrl+C still
                # stops the run, but the history knows what happened here.
                raise asyncio.CancelledError

        except BaseException:
            if opened and not closed:
                await self._close_interrupted(
                    request,
                    record,
                    invocation,
                    started,
                    sink.process_id if sink else None,
                )
            raise

        return ExecutionReport(
            record=finished,
            classification=classification,
            stream=stream,
            scope=scope,
            state=refreshed,
            invocation=invocation,
            logs_dir=self._executions_dir(request.task_id, execution_id),
        )

    # ------------------------------------------------------------------ #

    async def _close_interrupted(
        self,
        request: ExecutionRequest,
        record: ExecutionRecord,
        invocation: AgentInvocation,
        started: float,
        process_id: int | None,
        detail: str = "the execution was stopped before it produced a result",
    ) -> None:
        """Record a started execution that ended without producing an outcome."""
        finished = record.model_copy(
            update={
                "status": ExecutionStatus.INTERRUPTED,
                "outcome": ExecutionOutcome.INTERRUPTED,
                "finished_at": self._services.clock.now(),
                "process_id": process_id,
                "detail": f"{detail}; the workspace was left untouched",
                "duration_seconds": round(time.monotonic() - started, 3),
                "invocation_profile": invocation.profile,
            }
        )
        await self._executions.save(finished)
        await self._append_finished(request, finished, None)

    def _process_request(self, invocation: AgentInvocation) -> ProcessRequest:
        """Turn an invocation into a process request.

        The environment is inherited so the CLI finds the login the user already
        has. FlowMarshal adds nothing to it and serialises none of it.
        """
        return ProcessRequest(
            command=invocation.command,
            cwd=invocation.cwd,
            env=dict(invocation.env),
            inherit_env=True,
            timeout_seconds=invocation.timeout_seconds,
            stdin_payload=invocation.stdin_payload,
        )

    def _initial_record(
        self, request: ExecutionRequest, invocation: AgentInvocation, execution_id: str
    ) -> ExecutionRecord:
        return ExecutionRecord(
            execution_id=execution_id,
            task_id=request.task_id,
            assignment_id=request.assignment_id,
            agent_id=request.agent_id,
            workspace_id=request.workspace_id,
            status=ExecutionStatus.RUNNING,
            trigger=request.trigger,
            started_at=self._services.clock.now(),
            model=invocation.model,
            invocation_profile=invocation.profile,
            safety_level=invocation.safety_level,
            prompt_delivery=invocation.prompt_delivery,
            redacted_command=list(invocation.redacted_command(self._policy)),
            workspace_path=request.workspace_path,
            resumed_session_id=request.resume_session_id,
        )

    def _finish_record(
        self,
        record: ExecutionRecord,
        *,
        invocation: AgentInvocation,
        result: ProcessResult,
        stream: ParsedStream,
        classification: Classification,
        logs: ExecutionLogWriter,
        duration: float,
        process_id: int | None,
    ) -> ExecutionRecord:
        session = None
        if stream.session_id:
            session = AgentSessionReference(
                provider=record.agent_id,
                native_id=stream.session_id,
                created_by_execution=record.execution_id,
            )

        summary = ""
        if stream.envelope is not None:
            summary = stream.envelope.summary
        summary = summary or stream.final_text[:500]

        return record.model_copy(
            update={
                "status": classification.status,
                "outcome": classification.outcome,
                "finished_at": self._services.clock.now(),
                "exit_code": result.exit_code,
                "process_id": process_id,
                "session": session,
                "summary": self._policy.redact_text(summary),
                "detail": classification.detail or result.detail,
                "event_count": logs.event_count,
                "malformed_event_lines": stream.malformed_lines,
                "stdout_truncated": logs.stdout_truncated,
                "stderr_truncated": logs.stderr_truncated,
                "duration_seconds": round(duration, 3),
                "invocation_profile": invocation.profile,
            }
        )

    def _result_document(
        self, record: ExecutionRecord, stream: ParsedStream, scope: ScopeReport | None
    ) -> dict[str, object]:
        """``result.yaml``: what FlowMarshal concluded, and what the agent said.

        Both are kept, clearly separated. The agent's envelope is a claim; the
        classification and the scope report are FlowMarshal's own findings.
        """
        return {
            "schema_version": 1,
            "execution_id": record.execution_id,
            "status": record.status.value,
            "outcome": record.outcome.value if record.outcome else None,
            "exit_code": record.exit_code,
            "duration_seconds": record.duration_seconds,
            "session_id": record.session.native_id if record.session else None,
            "flowmarshal": {
                "detail": record.detail,
                "event_count": record.event_count,
                "malformed_event_lines": record.malformed_event_lines,
                "stdout_truncated": record.stdout_truncated,
                "stderr_truncated": record.stderr_truncated,
            },
            "agent_report": (stream.envelope.model_dump(mode="json") if stream.envelope else None),
            "scope": scope.model_dump(mode="json") if scope else None,
        }

    async def _scope_report(
        self, request: ExecutionRequest, execution_id: str, cancelled: bool
    ) -> ScopeReport | None:
        """Check the workspace unless there is nothing to check."""
        if cancelled:
            return None
        try:
            state = await self._services.project(request.task_id)
            current = state.assignment(request.assignment_id)
            if current is None:  # pragma: no cover - checked by the caller
                return None
            return await self._scope.check(
                current,
                request.workspace_path,
                execution_id=execution_id,
                base_commit=request.base_commit,
            )
        except FlowMarshalError:
            logger.warning("Scope check failed for %s", execution_id, exc_info=True)
            return None

    async def _ensure_task_active(self, task_id: str) -> None:
        """Record the CREATED -> ACTIVE transition, once per task.

        The projector refuses an execution on a task that is not ACTIVE, so this
        event is load-bearing rather than decorative - the same rule phase 2
        established for ``ASSIGNMENT_STARTED``.
        """
        services = self._services
        state = await services.project(task_id)
        if state.status is not TaskStatus.CREATED:
            return

        await services.events.append(
            task_id,
            services.event_factory.task_status_changed(
                task_id,
                TaskStatusChangedPayload(
                    previous=TaskStatus.CREATED,
                    current=TaskStatus.ACTIVE,
                    reason="First agent execution started",
                ),
            ),
        )

    async def _append_started(
        self, request: ExecutionRequest, record: ExecutionRecord, invocation: AgentInvocation
    ) -> None:
        services = self._services
        await self._ensure_task_active(request.task_id)
        await services.events.append(
            request.task_id,
            services.event_factory.agent_execution_started(
                request.task_id,
                AgentExecutionStartedPayload(
                    execution_id=record.execution_id,
                    assignment_id=record.assignment_id,
                    agent_id=record.agent_id,
                    workspace_id=record.workspace_id,
                    trigger=record.trigger.value,
                    invocation_profile=invocation.profile,
                    safety_level=invocation.safety_level.value,
                    model=invocation.model,
                    resumed_session_id=request.resume_session_id,
                ),
            ),
        )

    async def _append_finished(
        self, request: ExecutionRequest, record: ExecutionRecord, scope: ScopeReport | None
    ) -> TaskState:
        services = self._services
        outcome = record.outcome or ExecutionOutcome.FAILED

        await services.events.append(
            request.task_id,
            services.event_factory.agent_execution_finished(
                request.task_id,
                AgentExecutionFinishedPayload(
                    execution_id=record.execution_id,
                    assignment_id=record.assignment_id,
                    agent_id=record.agent_id,
                    status=record.status.value,
                    outcome=outcome.value,
                    exit_code=record.exit_code,
                    duration_seconds=record.duration_seconds,
                    session_id=record.session.native_id if record.session else None,
                    summary=record.summary[:2000],
                    scope_violations=len(scope.violations) if scope else 0,
                    unexpected_commits=len(scope.unexpected_commits) if scope else 0,
                ),
            ),
        )

        if outcome not in {ExecutionOutcome.SUCCESS, ExecutionOutcome.INTERRUPTED}:
            await services.events.append(
                request.task_id,
                services.event_factory.agent_execution_blocked(
                    request.task_id,
                    AgentExecutionBlockedPayload(
                        execution_id=record.execution_id,
                        assignment_id=record.assignment_id,
                        agent_id=record.agent_id,
                        outcome=outcome.value,
                        detail=record.detail[:2000],
                        suggested_command=_suggestion(record, request),
                    ),
                ),
            )

        return await services.refresh_state(request.task_id)

    def _executions_dir(self, task_id: str, execution_id: str) -> Path:
        return self._executions.run_directory(task_id, execution_id)


def _interrupted_result(invocation: AgentInvocation) -> ProcessResult:
    """The stand-in result for a process FlowMarshal stopped itself."""
    return ProcessResult(
        command=tuple(invocation.command),
        outcome=ProcessOutcome.COMPLETED,
        exit_code=None,
        detail="interrupted",
    )


def _suggestion(record: ExecutionRecord, request: ExecutionRequest) -> str:
    """What the user can do about a blocked execution.

    A quota is the case that matters: the work is fine, the agent is not
    available, and the fix is another agent. FlowMarshal suggests it and never
    does it on its own - choosing who continues your work is a decision.
    """
    if record.outcome is ExecutionOutcome.QUOTA:
        return (
            f"flowmarshal handoff {request.task_id} "
            f"--from-assignment {request.assignment_id} --to-agent <other-agent>"
        )
    if record.outcome in {ExecutionOutcome.AUTH_REQUIRED, ExecutionOutcome.PERMISSION_REQUIRED}:
        return f"flowmarshal agent probe {record.agent_id}"
    if record.outcome is ExecutionOutcome.NEEDS_INPUT:
        return (
            f"flowmarshal task continue-assignment {request.task_id} "
            f'--assignment {request.assignment_id} --message "<your answer>"'
        )
    return ""
