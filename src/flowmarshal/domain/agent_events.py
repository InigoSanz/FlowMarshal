"""Provider output, normalised into events FlowMarshal understands.

Every provider streams something different, and the differences are not
superficial: one emits a JSON document at the end, another a line per tool call,
another only prose. So there is no universal parser here - there is a small
neutral vocabulary, and one parser per provider that maps its dialect onto it.

Two rules the parsers follow, both learned the hard way:

* **Unknown fields are kept, not rejected.** A provider adding a field to its
  own output is not a FlowMarshal failure.
* **An event labelled "error" is not automatically fatal.** Agents report
  recoverable errors constantly; the outcome comes from the terminal event and
  the exit code, not from the scariest line in the stream.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from flowmarshal.domain.clock import UtcDatetime

__all__ = [
    "AgentEventSeverity",
    "AgentEventType",
    "AgentResultEnvelope",
    "AgentStreamEvent",
    "AgentStreamParser",
    "ParsedStream",
]

#: Long enough for a real message, short enough that a runaway line cannot fill
#: the disk through the event log.
MAX_EVENT_TEXT = 8000


class AgentEventType(StrEnum):
    """The neutral vocabulary every provider is mapped onto."""

    AGENT_SESSION_STARTED = "AGENT_SESSION_STARTED"
    AGENT_MESSAGE = "AGENT_MESSAGE"
    AGENT_TOOL_STARTED = "AGENT_TOOL_STARTED"
    AGENT_TOOL_FINISHED = "AGENT_TOOL_FINISHED"
    AGENT_WARNING = "AGENT_WARNING"
    AGENT_PROVIDER_ERROR = "AGENT_PROVIDER_ERROR"
    """The provider reported a problem. Not necessarily fatal."""

    AGENT_RESULT = "AGENT_RESULT"
    """The terminal event: the provider says this turn is over."""

    AGENT_RAW = "AGENT_RAW"
    """Output that could not be mapped. Kept rather than discarded."""


class AgentEventSeverity(StrEnum):
    """How much attention an event deserves."""

    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class AgentStreamEvent(BaseModel):
    """One normalised event from a provider's output."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    type: AgentEventType
    severity: AgentEventSeverity = AgentEventSeverity.INFO
    text: str = Field(default="", max_length=MAX_EVENT_TEXT)
    tool: str | None = None
    session_id: str | None = None
    provider_type: str = ""
    """The provider's own name for this event, kept for diagnosis."""

    sequence: int = Field(default=0, ge=0)
    occurred_at: UtcDatetime | None = None
    fields: dict[str, Any] = Field(default_factory=dict)
    """Selected extra fields the provider supplied. Never the whole payload."""

    @property
    def is_terminal(self) -> bool:
        """True when this event says the turn is over."""
        return self.type is AgentEventType.AGENT_RESULT


class AgentResultEnvelope(BaseModel):
    """The final block FlowMarshal asks the agent to emit.

    **Information, not truth.** It is what the agent says it did; the workspace,
    the exit code and Git say what actually happened. FlowMarshal cross-checks
    it and never lets it decide, on its own, that an assignment is finished.
    """

    model_config = ConfigDict(extra="allow")

    status: str = ""
    summary: str = Field(default="", max_length=MAX_EVENT_TEXT)
    completed: list[str] = Field(default_factory=list, max_length=64)
    pending: list[str] = Field(default_factory=list, max_length=64)
    questions: list[str] = Field(default_factory=list, max_length=64)
    commands_run: list[str] = Field(default_factory=list, max_length=64)

    @property
    def claims_completion(self) -> bool:
        """Whether the agent claims the assignment is done."""
        return self.status.strip().lower() in {"completed", "complete", "done", "success"}

    @property
    def needs_input(self) -> bool:
        """Whether the agent says it is waiting on a human."""
        return bool(self.questions) or self.status.strip().lower() in {
            "needs_input",
            "blocked",
            "question",
        }


class ParsedStream(BaseModel):
    """Everything one provider's output produced, after parsing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    events: list[AgentStreamEvent] = Field(default_factory=list)
    session_id: str | None = None
    envelope: AgentResultEnvelope | None = None
    final_text: str = Field(default="", max_length=MAX_EVENT_TEXT)
    malformed_lines: int = Field(default=0, ge=0)
    """Lines that should have been JSON and were not."""

    saw_terminal_event: bool = False

    @property
    def warnings(self) -> tuple[AgentStreamEvent, ...]:
        """Events the provider flagged as warnings."""
        return tuple(item for item in self.events if item.severity is AgentEventSeverity.WARNING)

    @property
    def provider_errors(self) -> tuple[AgentStreamEvent, ...]:
        """Errors the provider reported, fatal or not."""
        return tuple(item for item in self.events if item.severity is AgentEventSeverity.ERROR)


class AgentStreamParser:
    """Turns one provider's raw output into :class:`ParsedStream`.

    Stateful on purpose: providers stream, and a parser that had to be handed
    the whole output at once would force FlowMarshal to buffer everything before
    showing anything.
    """

    __slots__ = ()

    def feed_stdout(self, line: str) -> tuple[AgentStreamEvent, ...]:
        """Consume one stdout line, returning the events it produced."""
        raise NotImplementedError

    def feed_stderr(self, line: str) -> tuple[AgentStreamEvent, ...]:
        """Consume one stderr line. Most providers use it for diagnostics only."""
        raise NotImplementedError

    def finish(self) -> ParsedStream:
        """Return everything parsed so far."""
        raise NotImplementedError
