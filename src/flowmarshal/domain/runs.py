"""Executions: one process launched against an assignment.

An **assignment** is the work an agent has been given. An **execution** is one
process that was launched to do it. They are not the same thing and phase 5 stops
pretending they are: an assignment can take several turns, be relieved, hit a
quota and be retried, and each of those is its own process with its own logs,
exit code and session (ADR-0014).

So an execution has its own identity (``EXEC-XXXXXXXX``), its own status
vocabulary, and its own directory. The assignment keeps the lifecycle the user
cares about; the execution keeps what actually happened.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from flowmarshal.domain.assignments import AssignmentStatus
from flowmarshal.domain.capabilities import HeadlessSafetyLevel
from flowmarshal.domain.clock import UtcDatetime
from flowmarshal.domain.invocation import PromptDelivery

__all__ = [
    "AgentSessionReference",
    "ExecutionOutcome",
    "ExecutionRecord",
    "ExecutionStatus",
    "ExecutionSummary",
    "ExecutionTrigger",
    "assignment_status_for",
    "is_terminal_execution",
]


class ExecutionStatus(StrEnum):
    """Where one launched process stands.

    Deliberately not the assignment's vocabulary. A process that exits cleanly
    has *finished*; whether the assignment is done is a different question, and
    in phase 5 only a human can answer it.
    """

    STARTING = "STARTING"
    """Recorded, process not confirmed running yet."""

    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    """The turn completed. Says nothing about the work being acceptable."""

    NEEDS_INPUT = "NEEDS_INPUT"
    """The agent stopped to ask something."""

    BLOCKED_QUOTA = "BLOCKED_QUOTA"
    BLOCKED_PERMISSION = "BLOCKED_PERMISSION"
    """The provider refused an action, or needs authentication."""

    TIMED_OUT = "TIMED_OUT"
    INTERRUPTED = "INTERRUPTED"
    """Ctrl+C, or FlowMarshal shutting the process down."""

    FAILED = "FAILED"


#: Statuses after which the process is gone.
TERMINAL_EXECUTION_STATUSES: frozenset[ExecutionStatus] = frozenset(
    {
        ExecutionStatus.SUCCEEDED,
        ExecutionStatus.NEEDS_INPUT,
        ExecutionStatus.BLOCKED_QUOTA,
        ExecutionStatus.BLOCKED_PERMISSION,
        ExecutionStatus.TIMED_OUT,
        ExecutionStatus.INTERRUPTED,
        ExecutionStatus.FAILED,
    }
)


def is_terminal_execution(status: ExecutionStatus) -> bool:
    """True when no further output will arrive for this execution."""
    return status in TERMINAL_EXECUTION_STATUSES


class ExecutionOutcome(StrEnum):
    """Why an execution ended, in provider-neutral terms.

    Classification is evidence-based: exit code, terminal event, and patterns the
    adapter declares. It never involves reading a provider's private files or
    guessing how much quota is left.
    """

    SUCCESS = "SUCCESS"
    NEEDS_INPUT = "NEEDS_INPUT"
    QUOTA = "QUOTA"
    AUTH_REQUIRED = "AUTH_REQUIRED"
    PERMISSION_REQUIRED = "PERMISSION_REQUIRED"
    TIMEOUT = "TIMEOUT"
    INTERRUPTED = "INTERRUPTED"
    FAILED = "FAILED"


#: How an execution's end reflects on the assignment holding it.
#:
#: The important line is the first one: a process exiting 0 leaves the
#: assignment WAITING_FOR_USER, never COMPLETED. Automated verification arrives
#: in phase 7; until then a human accepts the work explicitly.
_ASSIGNMENT_STATUS: dict[ExecutionStatus, AssignmentStatus] = {
    ExecutionStatus.SUCCEEDED: AssignmentStatus.WAITING_FOR_USER,
    ExecutionStatus.NEEDS_INPUT: AssignmentStatus.WAITING_FOR_USER,
    ExecutionStatus.BLOCKED_QUOTA: AssignmentStatus.BLOCKED_QUOTA,
    ExecutionStatus.BLOCKED_PERMISSION: AssignmentStatus.BLOCKED,
    ExecutionStatus.TIMED_OUT: AssignmentStatus.BLOCKED,
    ExecutionStatus.INTERRUPTED: AssignmentStatus.BLOCKED,
    ExecutionStatus.FAILED: AssignmentStatus.FAILED,
}


def assignment_status_for(status: ExecutionStatus) -> AssignmentStatus | None:
    """The assignment status a finished execution implies, if any.

    ``None`` while the process is still starting or running: an assignment that
    is RUNNING stays RUNNING.
    """
    return _ASSIGNMENT_STATUS.get(status)


class ExecutionTrigger(StrEnum):
    """What caused this execution to be launched."""

    RUN = "RUN"
    """The scheduler, from ``flowmarshal run``."""

    START = "START"
    """An explicit ``task start``."""

    CONTINUE = "CONTINUE"
    """``task continue-assignment``: another turn on the same work."""

    HANDOFF = "HANDOFF"
    """The first turn of an assignment that relieved another."""


class AgentSessionReference(BaseModel):
    """A provider session FlowMarshal may be able to resume.

    Only ever populated from what the CLI itself printed. FlowMarshal does not
    read ``~/.claude``, ``~/.codex`` or any provider database to find one: a
    session id that the CLI did not offer is a session id FlowMarshal does not
    have (ADR-0014).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str = Field(min_length=1)
    native_id: str = Field(min_length=1, max_length=200)
    created_by_execution: str = Field(min_length=1)


class ExecutionSummary(BaseModel):
    """What the task's projection remembers about an execution.

    The full account stays in ``runs/<execution-id>/``. Keeping a summary in the
    projection means ``flowmarshal status`` does not have to open a directory per
    execution to say what is running.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    execution_id: str = Field(min_length=1)
    assignment_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    status: ExecutionStatus = ExecutionStatus.STARTING
    outcome: ExecutionOutcome | None = None
    trigger: ExecutionTrigger = ExecutionTrigger.RUN
    started_at: UtcDatetime
    finished_at: UtcDatetime | None = None
    process_id: int | None = None
    session_id: str | None = None
    exit_code: int | None = None
    invocation_profile: str = ""
    model: str | None = None
    summary: str = Field(default="", max_length=2000)
    blocked_detail: str = Field(default="", max_length=2000)
    suggested_command: str = Field(default="", max_length=500)
    scope_violations: int = Field(default=0, ge=0)
    unexpected_commits: int = Field(default=0, ge=0)
    duration_seconds: float = Field(default=0.0, ge=0)

    @property
    def is_running(self) -> bool:
        """True while the projection believes a process is alive.

        Believing is not knowing: the process may have died with the machine.
        ``flowmarshal execution reconcile`` is what checks.
        """
        return self.status in {ExecutionStatus.STARTING, ExecutionStatus.RUNNING}

    @property
    def is_acceptable(self) -> bool:
        """True when this execution could support accepting the assignment."""
        return self.status is ExecutionStatus.SUCCEEDED


class ExecutionRecord(BaseModel):
    """The persisted account of one execution: ``runs/EXEC-XXXXXXXX/execution.yaml``.

    Arguments are stored **redacted**, and the prompt is not stored here at all -
    it lives under ``prompts/``. What stays is the shape of the call, which is
    what a later reader needs.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = 1
    execution_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    assignment_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    workspace_id: str | None = None

    status: ExecutionStatus = ExecutionStatus.STARTING
    outcome: ExecutionOutcome | None = None
    trigger: ExecutionTrigger = ExecutionTrigger.RUN

    started_at: UtcDatetime
    finished_at: UtcDatetime | None = None
    process_id: int | None = None
    exit_code: int | None = None

    model: str | None = None
    invocation_profile: str = ""
    safety_level: HeadlessSafetyLevel = HeadlessSafetyLevel.UNAVAILABLE
    prompt_delivery: PromptDelivery = PromptDelivery.STDIN
    redacted_command: list[str] = Field(default_factory=list)
    workspace_path: Path | None = None

    session: AgentSessionReference | None = None
    resumed_session_id: str | None = None
    """The session this turn continued, when it continued one."""

    summary: str = Field(default="", max_length=4000)
    detail: str = Field(default="", max_length=4000)
    event_count: int = Field(default=0, ge=0)
    malformed_event_lines: int = Field(default=0, ge=0)
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    duration_seconds: float = Field(default=0.0, ge=0)

    @property
    def is_finished(self) -> bool:
        """True when the process is no longer running."""
        return is_terminal_execution(self.status)

    @property
    def is_acceptable(self) -> bool:
        """True when this execution could support accepting the assignment.

        Only a clean finish qualifies. A run that hit a quota, asked a question
        or failed leaves work in an unknown state, and accepting it would be
        recording a conclusion nobody reached.
        """
        return self.status is ExecutionStatus.SUCCEEDED
