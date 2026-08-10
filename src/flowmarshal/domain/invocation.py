"""How a provider CLI is actually called.

Building an invocation is kept separate from running one, and both are kept out
of the application services. A service knows *that* an agent should work on an
assignment; only the adapter knows that this particular CLI wants ``exec``, a
``--sandbox`` flag and its prompt on stdin.

Nothing here builds a command line as a string. Arguments are a list from the
moment they are created until ``ProcessRunner`` hands them to the OS, so quoting
never enters the picture (ADR-0004).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from enum import StrEnum
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from flowmarshal.domain.capabilities import (
    AgentRuntimeCapabilities,
    HeadlessSafetyLevel,
    StructuredOutputFormat,
)
from flowmarshal.domain.redaction import RedactionPolicy

__all__ = [
    "MAX_ARGUMENT_PROMPT_CHARS",
    "AgentInvocation",
    "AgentInvocationBuilder",
    "InvocationPurpose",
    "PromptDelivery",
]

#: Windows caps a command line at ~32 767 characters, and the prompt is not the
#: only argument. Refusing well below that produces an actionable error instead
#: of a truncated prompt or an opaque OS failure.
MAX_ARGUMENT_PROMPT_CHARS = 8000


class PromptDelivery(StrEnum):
    """How the prompt reaches the CLI."""

    ARGUMENT = "ARGUMENT"
    """As a positional argument. Bounded by the command-line limit."""

    STDIN = "STDIN"
    """Written to standard input. Preferred whenever the CLI supports it."""


class InvocationPurpose(StrEnum):
    """What FlowMarshal is asking the agent to do."""

    EXECUTION = "EXECUTION"
    """Work on an assignment. Needs a workspace-bounded write mode."""

    PLANNING = "PLANNING"
    """Propose a plan. Must never be allowed to modify the workspace."""


class AgentInvocation(BaseModel):
    """One fully-decided call to a provider CLI.

    Immutable and inspectable: ``flowmarshal run --dry-run`` prints exactly this,
    which is the point. If FlowMarshal cannot show you what it would run, it has
    no business running it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    agent_id: str = Field(min_length=1)
    purpose: InvocationPurpose
    executable: str = Field(min_length=1)
    args: list[str] = Field(default_factory=list)
    cwd: Path
    """Always the assignment's worktree, never the user's checkout."""

    prompt_delivery: PromptDelivery
    stdin_payload: str | None = None
    timeout_seconds: float = Field(default=3600.0, gt=0)
    structured_output: StructuredOutputFormat = StructuredOutputFormat.NONE
    expects_session_id: bool = False
    safety_level: HeadlessSafetyLevel
    model: str | None = None
    profile: str = Field(default="", max_length=120)
    """Short label naming the shape of this call, e.g. ``codex:exec:json``.

    Persisted with the execution so a run can be understood months later without
    keeping the arguments themselves.
    """

    env: dict[str, str] = Field(default_factory=dict)
    """Extra variables only. The inherited environment is never serialised."""

    @model_validator(mode="after")
    def _prompt_delivery_is_consistent(self) -> Self:
        if self.prompt_delivery is PromptDelivery.STDIN and not self.stdin_payload:
            msg = "an invocation delivering the prompt on stdin needs a stdin_payload"
            raise ValueError(msg)
        if self.purpose is InvocationPurpose.PLANNING and self.safety_level.can_execute:
            # Planning is read-only by construction: an invocation that could
            # write is a planning invocation built wrong.
            msg = "a planning invocation must not be built with a write-capable safety level"
            raise ValueError(msg)
        return self

    @property
    def command(self) -> list[str]:
        """The full argument list, executable first."""
        return [self.executable, *self.args]

    def redacted_command(self, policy: RedactionPolicy | None = None) -> tuple[str, ...]:
        """The command as it may be shown or persisted.

        The prompt is never part of it - it travels on stdin, or is replaced by
        a placeholder when it has to be an argument.
        """
        resolved = policy or RedactionPolicy()
        return resolved.redact_arguments(self.command)

    @property
    def prompt_characters(self) -> int:
        """Size of the prompt, whichever way it is delivered."""
        return len(self.stdin_payload or "")


class AgentInvocationBuilder(ABC):
    """Turns a request plus observed capabilities into a concrete call.

    One implementation per provider. They share no argument parsing and no
    "universal" flag table, because the CLIs share neither.
    """

    __slots__ = ()

    @abstractmethod
    def build_execution(
        self,
        *,
        capabilities: AgentRuntimeCapabilities,
        prompt: str,
        workspace: Path,
        timeout_seconds: float,
        model: str | None = None,
        resume_session_id: str | None = None,
    ) -> AgentInvocation:
        """Build the call that puts this agent to work on an assignment.

        Raises:
            AgentNotExecutableError: The observed capabilities do not allow a
                bounded headless write mode.
            PromptTooLargeError: The prompt cannot be delivered safely.
        """

    @abstractmethod
    def build_planning(
        self,
        *,
        capabilities: AgentRuntimeCapabilities,
        prompt: str,
        workspace: Path,
        timeout_seconds: float,
        model: str | None = None,
    ) -> AgentInvocation:
        """Build a read-only call that asks this agent for a plan.

        Raises:
            AgentCannotPlanError: The observed capabilities do not allow it.
            PromptTooLargeError: The prompt cannot be delivered safely.
        """
