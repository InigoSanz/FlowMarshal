"""Parser for ``claude -p --output-format stream-json``.

Claude Code streams one JSON object per line: an ``init`` system line carrying
the session id, an ``assistant`` line per message (whose content may contain
tool calls), a ``user`` line carrying tool results, and a final ``result`` line.

Only the fields FlowMarshal actually uses are read. Everything else in a line is
ignored rather than rejected, so a new field on Claude's side is a non-event.
"""

from __future__ import annotations

from typing import Any

from flowmarshal.agents.parsers.common import JsonLinesParser, truncate
from flowmarshal.domain.agent_events import (
    AgentEventSeverity,
    AgentEventType,
    AgentStreamEvent,
)

__all__ = ["ClaudeStreamParser"]


class ClaudeStreamParser(JsonLinesParser):
    """Maps Claude Code's stream-json onto FlowMarshal's vocabulary."""

    __slots__ = ()

    def translate(self, payload: dict[str, Any]) -> tuple[AgentStreamEvent, ...]:
        kind = str(payload.get("type", ""))
        self.note_session(_text_or_none(payload.get("session_id")))

        if kind == "system":
            return (self._system(payload),)
        if kind == "assistant":
            return self._assistant(payload)
        if kind == "user":
            return self._user(payload)
        if kind == "result":
            return (self._result(payload),)

        return (
            AgentStreamEvent(
                type=AgentEventType.AGENT_RAW,
                text=truncate(str(payload)),
                provider_type=kind or "unknown",
                sequence=self.next_sequence(),
            ),
        )

    # ------------------------------------------------------------------ #

    def _system(self, payload: dict[str, Any]) -> AgentStreamEvent:
        subtype = str(payload.get("subtype", ""))
        if subtype == "init":
            return AgentStreamEvent(
                type=AgentEventType.AGENT_SESSION_STARTED,
                text=f"session started with model {payload.get('model', 'unknown')}",
                session_id=_text_or_none(payload.get("session_id")),
                provider_type=f"system/{subtype}",
                sequence=self.next_sequence(),
                fields=_selected(payload, ("model", "cwd", "permissionMode")),
            )
        return AgentStreamEvent(
            type=AgentEventType.AGENT_RAW,
            text=truncate(str(payload.get("subtype", payload))),
            provider_type=f"system/{subtype}",
            sequence=self.next_sequence(),
        )

    def _assistant(self, payload: dict[str, Any]) -> tuple[AgentStreamEvent, ...]:
        message = payload.get("message")
        blocks = message.get("content", []) if isinstance(message, dict) else []
        events: list[AgentStreamEvent] = []

        for block in blocks if isinstance(blocks, list) else []:
            if not isinstance(block, dict):
                continue
            block_type = str(block.get("type", ""))
            if block_type == "text":
                text = str(block.get("text", "")).strip()
                if text:
                    self.note_final_text(text)
                    events.append(
                        AgentStreamEvent(
                            type=AgentEventType.AGENT_MESSAGE,
                            text=truncate(text),
                            provider_type="assistant/text",
                            sequence=self.next_sequence() + len(events),
                        )
                    )
            elif block_type == "tool_use":
                events.append(
                    AgentStreamEvent(
                        type=AgentEventType.AGENT_TOOL_STARTED,
                        text=f"tool {block.get('name', 'unknown')}",
                        tool=_text_or_none(block.get("name")),
                        provider_type="assistant/tool_use",
                        sequence=self.next_sequence() + len(events),
                    )
                )

        return tuple(events)

    def _user(self, payload: dict[str, Any]) -> tuple[AgentStreamEvent, ...]:
        message = payload.get("message")
        blocks = message.get("content", []) if isinstance(message, dict) else []
        events: list[AgentStreamEvent] = []

        for block in blocks if isinstance(blocks, list) else []:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            failed = bool(block.get("is_error", False))
            events.append(
                AgentStreamEvent(
                    type=AgentEventType.AGENT_TOOL_FINISHED,
                    # A failed tool call is normal agent behaviour, so it is a
                    # warning at most. Only the result line decides the outcome.
                    severity=(AgentEventSeverity.WARNING if failed else AgentEventSeverity.INFO),
                    text=truncate(_content_text(block.get("content"))),
                    provider_type="user/tool_result",
                    sequence=self.next_sequence() + len(events),
                )
            )

        return tuple(events)

    def _result(self, payload: dict[str, Any]) -> AgentStreamEvent:
        text = str(payload.get("result", "")).strip()
        if text:
            self.note_final_text(text)
        failed = bool(payload.get("is_error", False))
        subtype = str(payload.get("subtype", ""))

        return AgentStreamEvent(
            type=AgentEventType.AGENT_RESULT,
            severity=AgentEventSeverity.ERROR if failed else AgentEventSeverity.INFO,
            text=truncate(text or subtype),
            session_id=_text_or_none(payload.get("session_id")),
            provider_type=f"result/{subtype}" if subtype else "result",
            sequence=self.next_sequence(),
            fields=_selected(payload, ("subtype", "is_error", "num_turns", "duration_ms")),
        )


def _text_or_none(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _content_text(content: object) -> str:
    """Flatten a tool result, which is either a string or a list of blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            str(item.get("text", ""))
            for item in content
            if isinstance(item, dict) and item.get("type") == "text"
        ]
        return " ".join(part for part in parts if part)
    return ""


def _selected(payload: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    """Keep a handful of named fields, never the whole payload."""
    return {key: payload[key] for key in keys if key in payload}
