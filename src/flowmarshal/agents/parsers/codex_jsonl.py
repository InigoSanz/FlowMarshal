"""Parser for ``codex exec --json``.

Codex emits JSON lines in two shapes depending on the build: an envelope with
the event nested under ``msg``, and a flatter object carrying ``type`` at the top
level. Both are accepted, because which one you get depends on the version the
user happens to have installed - exactly the situation ADR-0013 exists for.

Unrecognised event types are kept as raw events rather than dropped.
"""

from __future__ import annotations

from typing import Any

from flowmarshal.agents.parsers.common import JsonLinesParser, truncate
from flowmarshal.domain.agent_events import (
    AgentEventSeverity,
    AgentEventType,
    AgentStreamEvent,
)

__all__ = ["CodexJsonlParser"]

#: Event names that mean "this turn is over", across the shapes seen so far.
_TERMINAL_TYPES = frozenset({"task_complete", "turn.completed", "thread.completed"})

#: Names carrying the session identity.
_SESSION_TYPES = frozenset({"session_configured", "session.created", "thread.started"})

#: Names carrying an assistant message.
_MESSAGE_TYPES = frozenset({"agent_message", "agent_message_delta", "item.completed"})


class CodexJsonlParser(JsonLinesParser):
    """Maps Codex's JSONL events onto FlowMarshal's vocabulary."""

    __slots__ = ()

    def translate(self, payload: dict[str, Any]) -> tuple[AgentStreamEvent, ...]:
        body = payload.get("msg") if isinstance(payload.get("msg"), dict) else payload
        if not isinstance(body, dict):
            return (self._raw_event(payload),)  # pragma: no cover - defensive

        kind = str(body.get("type", ""))
        self.note_session(
            _text_or_none(body.get("session_id"))
            or _text_or_none(body.get("thread_id"))
            or _text_or_none(payload.get("session_id"))
        )

        if kind in _SESSION_TYPES:
            return (
                AgentStreamEvent(
                    type=AgentEventType.AGENT_SESSION_STARTED,
                    text=f"session started with model {body.get('model', 'unknown')}",
                    session_id=_text_or_none(body.get("session_id"))
                    or _text_or_none(body.get("thread_id")),
                    provider_type=kind,
                    sequence=self.next_sequence(),
                    fields=_selected(body, ("model", "cwd", "sandbox")),
                ),
            )

        if kind in _MESSAGE_TYPES:
            text = _message_text(body)
            if text:
                self.note_final_text(text)
            return (
                AgentStreamEvent(
                    type=AgentEventType.AGENT_MESSAGE,
                    text=truncate(text),
                    provider_type=kind,
                    sequence=self.next_sequence(),
                ),
            )

        if kind in {"exec_command_begin", "command.started", "tool.started"}:
            command = body.get("command")
            rendered = " ".join(command) if isinstance(command, list) else str(command or "")
            return (
                AgentStreamEvent(
                    type=AgentEventType.AGENT_TOOL_STARTED,
                    text=truncate(rendered),
                    tool="shell",
                    provider_type=kind,
                    sequence=self.next_sequence(),
                ),
            )

        if kind in {"exec_command_end", "command.finished", "tool.finished"}:
            exit_code = body.get("exit_code")
            failed = isinstance(exit_code, int) and exit_code != 0
            return (
                AgentStreamEvent(
                    type=AgentEventType.AGENT_TOOL_FINISHED,
                    # A command exiting non-zero is ordinary agent work, not a
                    # failed execution: the agent probably went on to fix it.
                    severity=(AgentEventSeverity.WARNING if failed else AgentEventSeverity.INFO),
                    text=f"exit {exit_code}" if exit_code is not None else "finished",
                    tool="shell",
                    provider_type=kind,
                    sequence=self.next_sequence(),
                ),
            )

        if kind in {"error", "stream_error", "turn.failed"}:
            return (
                AgentStreamEvent(
                    type=AgentEventType.AGENT_PROVIDER_ERROR,
                    severity=AgentEventSeverity.ERROR,
                    text=truncate(_message_text(body) or str(body)),
                    provider_type=kind,
                    sequence=self.next_sequence(),
                ),
            )

        if kind in _TERMINAL_TYPES:
            text = _message_text(body) or str(body.get("last_agent_message", ""))
            if text:
                self.note_final_text(text)
            return (
                AgentStreamEvent(
                    type=AgentEventType.AGENT_RESULT,
                    text=truncate(text),
                    provider_type=kind,
                    sequence=self.next_sequence(),
                ),
            )

        return (self._raw_event(body, kind),)

    def _raw_event(self, body: dict[str, Any], kind: str = "") -> AgentStreamEvent:
        return AgentStreamEvent(
            type=AgentEventType.AGENT_RAW,
            text=truncate(str(body)),
            provider_type=kind or "unknown",
            sequence=self.next_sequence(),
        )


def _message_text(body: dict[str, Any]) -> str:
    """Pull the human-readable text out of whichever field carries it."""
    for key in ("message", "text", "last_agent_message", "delta"):
        value = body.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()

    item = body.get("item")
    if isinstance(item, dict):
        for key in ("text", "message"):
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _text_or_none(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _selected(payload: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {key: payload[key] for key in keys if key in payload}
