"""Shared parsing machinery: JSON lines, and finding the final envelope."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from pydantic import ValidationError

from flowmarshal.domain.agent_events import (
    MAX_EVENT_TEXT,
    AgentEventSeverity,
    AgentEventType,
    AgentResultEnvelope,
    AgentStreamEvent,
    AgentStreamParser,
    ParsedStream,
)

__all__ = ["JsonLinesParser", "extract_envelope", "truncate"]

logger = logging.getLogger(__name__)

#: A fenced ``json`` block, which is how agents usually return structured text.
_FENCED_JSON = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def truncate(text: str, limit: int = MAX_EVENT_TEXT) -> str:
    """Bound a piece of provider text, saying so when it was cut."""
    if len(text) <= limit:
        return text
    return f"{text[: limit - 15]}… [truncated]"


def extract_envelope(text: str) -> AgentResultEnvelope | None:
    """Find FlowMarshal's final block in whatever the agent wrote.

    Tried in the order that fails safest: a fenced JSON block, then the last
    balanced object in the text. An agent that wrote prose around its JSON is
    still understood; an agent that wrote no JSON at all yields ``None``, and
    the execution is *not* lost - the files it changed are still there, and the
    caller says so rather than pretending the turn failed.
    """
    if not text.strip():
        return None

    for candidate in reversed(_candidates(text)):
        try:
            parsed = json.loads(candidate)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(parsed, dict) or "status" not in parsed:
            continue
        try:
            return AgentResultEnvelope.model_validate(parsed)
        except ValidationError:
            logger.debug("Envelope candidate did not validate", exc_info=True)
            continue
    return None


def _candidates(text: str) -> list[str]:
    """Every substring that might be the envelope, cheapest first."""
    found = [match.group(1) for match in _FENCED_JSON.finditer(text)]
    found.extend(_balanced_objects(text))
    return found


def _balanced_objects(text: str, limit: int = 8) -> list[str]:
    """Top-level ``{...}`` spans, matched by counting braces.

    A brace counter rather than a regular expression: JSON nests, and a regex
    that pretended otherwise would truncate the object at the first inner brace.
    """
    spans: list[str] = []
    depth = 0
    start = -1
    in_string = False
    escaped = False

    for index, character in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue

        if character == '"':
            in_string = True
        elif character == "{":
            if depth == 0:
                start = index
            depth += 1
        elif character == "}" and depth:
            depth -= 1
            if depth == 0 and start >= 0:
                spans.append(text[start : index + 1])
                if len(spans) >= limit:
                    break
    return spans


class JsonLinesParser(AgentStreamParser):
    """Base for providers that emit one JSON object per line.

    Unknown line shapes are kept as ``AGENT_RAW`` rather than dropped: a
    provider adding an event type is not a reason to lose it, and a malformed
    line is counted so the classifier can tell "output we could not read" from
    "output that said nothing".
    """

    __slots__ = ("_events", "_final_text", "_malformed", "_saw_terminal", "_session_id")

    def __init__(self) -> None:
        self._events: list[AgentStreamEvent] = []
        self._session_id: str | None = None
        self._final_text = ""
        self._malformed = 0
        self._saw_terminal = False

    # -- subclass hooks -------------------------------------------------- #

    def translate(self, payload: dict[str, Any]) -> tuple[AgentStreamEvent, ...]:
        """Map one decoded JSON object onto neutral events."""
        raise NotImplementedError

    # -- parser interface ------------------------------------------------ #

    def feed_stdout(self, line: str) -> tuple[AgentStreamEvent, ...]:
        stripped = line.strip()
        if not stripped:
            return ()

        if not stripped.startswith("{"):
            # Providers print the odd banner or progress line. Not an error, and
            # not JSON either: keep it, do not count it as malformed.
            return self._record((self._raw(stripped),))

        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError:
            self._malformed += 1
            logger.debug("Malformed JSON line from agent output")
            return self._record((self._raw(stripped, severity=AgentEventSeverity.WARNING),))

        if not isinstance(payload, dict):
            self._malformed += 1
            return self._record((self._raw(stripped, severity=AgentEventSeverity.WARNING),))

        return self._record(self.translate(payload))

    def feed_stderr(self, line: str) -> tuple[AgentStreamEvent, ...]:
        stripped = line.strip()
        if not stripped:
            return ()
        # stderr is diagnostics, not the transcript: recorded as a warning so it
        # is visible, never as the reason an execution is called a failure.
        return self._record(
            (
                AgentStreamEvent(
                    type=AgentEventType.AGENT_WARNING,
                    severity=AgentEventSeverity.WARNING,
                    text=truncate(stripped),
                    provider_type="stderr",
                    sequence=len(self._events) + 1,
                ),
            )
        )

    def finish(self) -> ParsedStream:
        return ParsedStream(
            events=list(self._events),
            session_id=self._session_id,
            envelope=extract_envelope(self._final_text),
            final_text=truncate(self._final_text),
            malformed_lines=self._malformed,
            saw_terminal_event=self._saw_terminal,
        )

    # -- helpers for subclasses ------------------------------------------ #

    def note_session(self, session_id: str | None) -> None:
        """Remember a session id the provider printed."""
        if session_id and not self._session_id:
            self._session_id = session_id

    def note_final_text(self, text: str) -> None:
        """Remember the agent's closing message, where the envelope lives."""
        if text:
            self._final_text = text

    def next_sequence(self) -> int:
        """Position of the event being built."""
        return len(self._events) + 1

    def _raw(
        self, text: str, *, severity: AgentEventSeverity = AgentEventSeverity.INFO
    ) -> AgentStreamEvent:
        return AgentStreamEvent(
            type=AgentEventType.AGENT_RAW,
            severity=severity,
            text=truncate(text),
            sequence=self.next_sequence(),
        )

    def _record(self, events: tuple[AgentStreamEvent, ...]) -> tuple[AgentStreamEvent, ...]:
        for event in events:
            self._events.append(event)
            if event.is_terminal:
                self._saw_terminal = True
        return events
