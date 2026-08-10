"""Fallback parser for providers that only produce prose.

Claims nothing it cannot see. There are no tool events here, no session id and
no per-message boundaries, because a plain-text CLI does not provide them -
and inventing structure from indentation or emoji would be exactly the fragile
guessing this design set out to avoid.

What it does provide: the text, bounded; the final envelope if the agent wrote
one; and a terminal event, because the process ending *is* the end of the turn.
"""

from __future__ import annotations

from flowmarshal.agents.parsers.common import extract_envelope, truncate
from flowmarshal.domain.agent_events import (
    MAX_EVENT_TEXT,
    AgentEventSeverity,
    AgentEventType,
    AgentStreamEvent,
    AgentStreamParser,
    ParsedStream,
)

__all__ = ["TextStreamParser"]

#: Enough of a transcript to understand a turn without keeping all of it in
#: memory; the full text is on disk in ``stdout.log`` either way.
MAX_BUFFERED_CHARS = 200_000


class TextStreamParser(AgentStreamParser):
    """Collects plain output, and finds the envelope in it if there is one."""

    __slots__ = ("_events", "_stderr", "_stdout")

    def __init__(self) -> None:
        self._stdout: list[str] = []
        self._stderr: list[str] = []
        self._events: list[AgentStreamEvent] = []

    def feed_stdout(self, line: str) -> tuple[AgentStreamEvent, ...]:
        if not line.strip():
            return ()
        self._append(self._stdout, line)
        event = AgentStreamEvent(
            type=AgentEventType.AGENT_MESSAGE,
            text=truncate(line),
            provider_type="stdout",
            sequence=len(self._events) + 1,
        )
        self._events.append(event)
        return (event,)

    def feed_stderr(self, line: str) -> tuple[AgentStreamEvent, ...]:
        if not line.strip():
            return ()
        self._append(self._stderr, line)
        event = AgentStreamEvent(
            type=AgentEventType.AGENT_WARNING,
            severity=AgentEventSeverity.WARNING,
            text=truncate(line),
            provider_type="stderr",
            sequence=len(self._events) + 1,
        )
        self._events.append(event)
        return (event,)

    def finish(self) -> ParsedStream:
        text = "\n".join(self._stdout)
        return ParsedStream(
            events=list(self._events),
            session_id=None,
            envelope=extract_envelope(text),
            final_text=truncate(text, MAX_EVENT_TEXT),
            malformed_lines=0,
            # The process ending is the only terminal signal a text CLI gives.
            saw_terminal_event=bool(self._stdout),
        )

    @staticmethod
    def _append(buffer: list[str], line: str) -> None:
        if sum(len(item) for item in buffer) < MAX_BUFFERED_CHARS:
            buffer.append(line)
