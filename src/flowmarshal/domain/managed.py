"""The managed-execution contract, and how an outcome is decided.

A fourth agent capability, alongside metadata, in-process execution and planning
(ADR-0007, ADR-0012, ADR-0014). A *managed* adapter is one FlowMarshal can drive
as an external process: it knows how to build its own invocation, how to parse
its own output, and what its own failures look like.

Classification lives here rather than in each adapter because the *decision* is
the same everywhere - timeout beats everything, a quota is a quota, exit code
matters last - while the *evidence* differs per provider. Providers supply
evidence; this module applies it.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from flowmarshal.domain.agent_events import (
    AgentStreamParser,
    ParsedStream,
)
from flowmarshal.domain.agents import AgentAdapter
from flowmarshal.domain.capabilities import AgentRuntimeCapabilities
from flowmarshal.domain.clock import UtcDatetime
from flowmarshal.domain.invocation import AgentInvocationBuilder
from flowmarshal.domain.process import ProcessOutcome
from flowmarshal.domain.runs import ExecutionOutcome, ExecutionStatus

__all__ = [
    "Classification",
    "ManagedAgentAdapter",
    "OutcomeEvidence",
    "classify_outcome",
]


class OutcomeEvidence(BaseModel):
    """What a given provider's failures look like.

    Patterns are matched case-insensitively against the process output and the
    provider's own error events. They are configuration, not code, because the
    wording of a quota message changes far more often than FlowMarshal ships -
    and because a user running a localised CLI needs to be able to add theirs.

    None of this involves reading a provider's private files or asking a service
    how much quota is left. It is what the CLI printed, and nothing else.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    quota_patterns: list[str] = Field(default_factory=list)
    auth_patterns: list[str] = Field(default_factory=list)
    permission_patterns: list[str] = Field(default_factory=list)
    needs_input_patterns: list[str] = Field(default_factory=list)

    quota_exit_codes: list[int] = Field(default_factory=list)
    auth_exit_codes: list[int] = Field(default_factory=list)

    def merged_with(self, extra: OutcomeEvidence | None) -> OutcomeEvidence:
        """Combine the adapter's defaults with what the user configured."""
        if extra is None:
            return self
        return OutcomeEvidence(
            quota_patterns=[*self.quota_patterns, *extra.quota_patterns],
            auth_patterns=[*self.auth_patterns, *extra.auth_patterns],
            permission_patterns=[*self.permission_patterns, *extra.permission_patterns],
            needs_input_patterns=[*self.needs_input_patterns, *extra.needs_input_patterns],
            quota_exit_codes=[*self.quota_exit_codes, *extra.quota_exit_codes],
            auth_exit_codes=[*self.auth_exit_codes, *extra.auth_exit_codes],
        )


@dataclass(frozen=True, slots=True)
class Classification:
    """What FlowMarshal concluded about a finished process."""

    status: ExecutionStatus
    outcome: ExecutionOutcome
    detail: str = ""

    @property
    def is_success(self) -> bool:
        """True when the turn completed without needing anybody."""
        return self.status is ExecutionStatus.SUCCEEDED


def _matches(patterns: list[str], haystack: str) -> str | None:
    """First pattern that matches, or ``None``. Invalid patterns are skipped."""
    for pattern in patterns:
        try:
            found = re.search(pattern, haystack, re.IGNORECASE)
        except re.error:
            continue
        if found:
            return pattern
    return None


def classify_outcome(
    *,
    exit_code: int | None,
    process_outcome: ProcessOutcome,
    stream: ParsedStream,
    evidence: OutcomeEvidence,
    expected_structured: bool,
    cancelled: bool = False,
) -> Classification:
    """Decide how an execution ended.

    The order is the whole design:

    1. **Cancellation and timeout win.** They are facts about the process, not
       opinions about its output.
    2. **Then the provider's own words**, for the things only it can tell us: a
       quota, an expired login, a refused permission.
    3. **Then the exit code**, which is the coarsest signal and the last resort.

    A provider error *event* never decides on its own. Agents report recoverable
    errors constantly - a failed command, a missing file - and treating the
    scariest line in a stream as fatal would fail runs that succeeded.
    """
    if cancelled:
        return Classification(
            ExecutionStatus.INTERRUPTED,
            ExecutionOutcome.INTERRUPTED,
            "the execution was interrupted; the workspace was left untouched",
        )

    if process_outcome is ProcessOutcome.TIMED_OUT:
        return Classification(
            ExecutionStatus.TIMED_OUT,
            ExecutionOutcome.TIMEOUT,
            "the agent did not finish within the configured timeout",
        )

    if process_outcome in {ProcessOutcome.NOT_FOUND, ProcessOutcome.FAILED_TO_START}:
        return Classification(
            ExecutionStatus.FAILED,
            ExecutionOutcome.FAILED,
            "the agent CLI could not be started",
        )

    haystack = "\n".join(
        [
            stream.final_text,
            *(item.text for item in stream.provider_errors),
            *(item.text for item in stream.warnings),
        ]
    )

    if exit_code in evidence.quota_exit_codes or _matches(evidence.quota_patterns, haystack):
        return Classification(
            ExecutionStatus.BLOCKED_QUOTA,
            ExecutionOutcome.QUOTA,
            "the provider reported a usage limit",
        )

    if exit_code in evidence.auth_exit_codes or _matches(evidence.auth_patterns, haystack):
        return Classification(
            ExecutionStatus.BLOCKED_PERMISSION,
            ExecutionOutcome.AUTH_REQUIRED,
            "the provider needs authentication",
        )

    if _matches(evidence.permission_patterns, haystack):
        return Classification(
            ExecutionStatus.BLOCKED_PERMISSION,
            ExecutionOutcome.PERMISSION_REQUIRED,
            "the provider refused an action for lack of permission",
        )

    envelope = stream.envelope
    if (envelope is not None and envelope.needs_input) or _matches(
        evidence.needs_input_patterns, haystack
    ):
        return Classification(
            ExecutionStatus.NEEDS_INPUT,
            ExecutionOutcome.NEEDS_INPUT,
            "the agent stopped to ask a question",
        )

    if exit_code == 0:
        if expected_structured and not stream.saw_terminal_event and stream.malformed_lines:
            return Classification(
                ExecutionStatus.FAILED,
                ExecutionOutcome.FAILED,
                (
                    f"the agent exited cleanly but its structured output could not be parsed "
                    f"({stream.malformed_lines} malformed line(s)); any files it changed are "
                    f"still in the workspace"
                ),
            )
        return Classification(ExecutionStatus.SUCCEEDED, ExecutionOutcome.SUCCESS)

    return Classification(
        ExecutionStatus.FAILED,
        ExecutionOutcome.FAILED,
        f"the agent exited with code {exit_code}",
    )


class ManagedAgentAdapter(AgentAdapter, AgentInvocationBuilder, ABC):
    """An agent FlowMarshal can drive as an external process.

    Separate from :class:`~flowmarshal.domain.execution.ExecutableAgentAdapter`,
    which describes the in-process fake of phase 2. A managed adapter never runs
    anything itself: it says what to run, how to read the answer, and what its
    failures look like. Launching is the supervisor's job, through
    ``ProcessRunner``.
    """

    __slots__ = ()

    @abstractmethod
    async def probe_runtime(self, *, now: UtcDatetime) -> AgentRuntimeCapabilities:
        """Observe what the installed CLI can do, without sending it a prompt.

        Runs only non-agentive commands (``--version``, ``--help``), so it
        consumes no quota and can be called freely.
        """

    @abstractmethod
    def parser(self, capabilities: AgentRuntimeCapabilities) -> AgentStreamParser:
        """A parser for this provider's output in its current mode."""

    @abstractmethod
    def outcome_evidence(self) -> OutcomeEvidence:
        """What this provider's quota, auth and permission failures look like."""
