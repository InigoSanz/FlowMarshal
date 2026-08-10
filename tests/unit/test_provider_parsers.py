"""One parser per provider, and what each has to tolerate."""

from __future__ import annotations

import pytest

from flowmarshal.agents.parsers import (
    ClaudeStreamParser,
    CodexJsonlParser,
    TextStreamParser,
    extract_envelope,
)
from flowmarshal.domain.agent_events import AgentEventSeverity, AgentEventType


def parse(parser, lines: list[str], *, stderr: list[str] | None = None):
    for line in lines:
        parser.feed_stdout(line)
    for line in stderr or []:
        parser.feed_stderr(line)
    return parser.finish()


# --------------------------------------------------------------------------- #
# Claude stream-json
# --------------------------------------------------------------------------- #


def test_claude_stream_is_mapped_onto_the_neutral_vocabulary(agent_lines) -> None:
    parsed = parse(ClaudeStreamParser(), agent_lines("claude-stream.jsonl"))

    kinds = [event.type for event in parsed.events]
    assert kinds[0] is AgentEventType.AGENT_SESSION_STARTED
    assert AgentEventType.AGENT_TOOL_STARTED in kinds
    assert AgentEventType.AGENT_TOOL_FINISHED in kinds
    assert kinds[-1] is AgentEventType.AGENT_RESULT
    assert parsed.saw_terminal_event
    assert parsed.session_id == "11111111-2222-3333-4444-555555555555"


def test_claude_unknown_fields_do_not_break_anything(agent_lines) -> None:
    """The fixture carries ``unknown_future_field`` on purpose."""
    parsed = parse(ClaudeStreamParser(), agent_lines("claude-stream.jsonl"))

    assert parsed.malformed_lines == 0
    assert parsed.envelope is not None


def test_a_failed_tool_call_is_a_warning_not_a_failure(agent_lines) -> None:
    """Agents fail commands constantly; only the result line decides."""
    parsed = parse(ClaudeStreamParser(), agent_lines("claude-stream.jsonl"))

    warnings = [event for event in parsed.events if event.severity is AgentEventSeverity.WARNING]
    assert warnings
    assert parsed.envelope is not None
    assert parsed.envelope.claims_completion


def test_the_final_envelope_is_read_out_of_the_result_text(agent_lines) -> None:
    parsed = parse(ClaudeStreamParser(), agent_lines("claude-stream.jsonl"))

    assert parsed.envelope is not None
    assert parsed.envelope.summary == "Added the orders endpoint and its tests"
    assert parsed.envelope.completed == ["endpoint", "tests"]


def test_a_truncated_stream_keeps_what_arrived(agent_lines) -> None:
    """A process killed mid-stream still produced work worth recording."""
    lines = agent_lines("claude-stream.jsonl")[:4]

    parsed = parse(ClaudeStreamParser(), lines)

    assert not parsed.saw_terminal_event
    assert parsed.session_id is not None
    assert parsed.envelope is None
    assert len(parsed.events) >= 3


def test_a_malformed_json_line_is_counted_not_fatal() -> None:
    parsed = parse(
        ClaudeStreamParser(),
        ['{"type":"system","subtype":"init","session_id":"abc"}', '{"type":"assist'],
    )

    assert parsed.malformed_lines == 1
    assert parsed.session_id == "abc"


def test_a_non_json_banner_line_is_not_malformed() -> None:
    parsed = parse(ClaudeStreamParser(), ["Welcome to the CLI", '{"type":"result"}'])

    assert parsed.malformed_lines == 0
    assert parsed.saw_terminal_event


def test_stderr_becomes_a_warning_and_never_the_verdict() -> None:
    parsed = parse(
        ClaudeStreamParser(),
        ['{"type":"result","subtype":"success","result":"fine"}'],
        stderr=["npm warn deprecated something"],
    )

    assert parsed.warnings
    assert parsed.saw_terminal_event


# --------------------------------------------------------------------------- #
# Codex JSONL
# --------------------------------------------------------------------------- #


def test_codex_msg_wrapped_events_are_understood(agent_lines) -> None:
    parsed = parse(CodexJsonlParser(), agent_lines("codex-events.jsonl"))

    assert parsed.session_id == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    assert parsed.saw_terminal_event
    assert parsed.envelope is not None
    assert parsed.envelope.summary == "Orders screen now calls the endpoint"


def test_codex_flat_events_are_also_understood(agent_lines) -> None:
    """Which shape you get depends on the installed build (ADR-0013)."""
    parsed = parse(CodexJsonlParser(), agent_lines("codex-events-flat.jsonl"))

    assert parsed.session_id == "99999999-8888-7777-6666-555555555555"
    assert parsed.saw_terminal_event
    assert parsed.envelope is not None


def test_a_provider_error_event_is_recorded_without_being_fatal(agent_lines) -> None:
    """The fixture's error event is followed by a successful retry."""
    parsed = parse(CodexJsonlParser(), agent_lines("codex-events.jsonl"))

    assert parsed.provider_errors
    assert parsed.saw_terminal_event
    assert parsed.envelope is not None
    assert parsed.envelope.claims_completion


def test_an_unrecognised_codex_event_is_kept_as_raw() -> None:
    parsed = parse(CodexJsonlParser(), ['{"msg":{"type":"something_new","detail":"hello"}}'])

    assert parsed.events[0].type is AgentEventType.AGENT_RAW
    assert parsed.events[0].provider_type == "something_new"
    assert parsed.malformed_lines == 0


# --------------------------------------------------------------------------- #
# Text fallback
# --------------------------------------------------------------------------- #


def test_the_text_parser_claims_no_structure_it_cannot_see() -> None:
    parsed = parse(TextStreamParser(), ["Working on it", "Done."])

    assert parsed.session_id is None
    assert all(event.type is AgentEventType.AGENT_MESSAGE for event in parsed.events)
    assert parsed.saw_terminal_event


def test_the_text_parser_still_finds_an_envelope() -> None:
    parsed = parse(
        TextStreamParser(),
        [
            "I changed two files.",
            "```json",
            '{"status": "needs_input", "summary": "which database?",',
            ' "questions": ["postgres or sqlite?"]}',
            "```",
        ],
    )

    assert parsed.envelope is not None
    assert parsed.envelope.needs_input


# --------------------------------------------------------------------------- #
# Envelope extraction
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "text",
    [
        '```json\n{"status": "completed", "summary": "s"}\n```',
        'prose before {"status": "completed", "summary": "s"} prose after',
        '```\n{"status": "completed", "summary": "s", "nested": {"a": {"b": 1}}}\n```',
    ],
)
def test_an_envelope_is_found_however_the_agent_wrapped_it(text: str) -> None:
    envelope = extract_envelope(text)

    assert envelope is not None
    assert envelope.claims_completion


@pytest.mark.parametrize("text", ["", "no json here", '{"not_an_envelope": true}', "{broken"])
def test_no_envelope_is_invented(text: str) -> None:
    assert extract_envelope(text) is None


def test_the_last_envelope_wins_when_an_agent_writes_several() -> None:
    """Agents quote examples. The final block is the answer."""
    text = (
        '```json\n{"status": "failed", "summary": "an example of what not to do"}\n```\n'
        "and here is my real answer\n"
        '```json\n{"status": "completed", "summary": "the real one"}\n```'
    )

    envelope = extract_envelope(text)

    assert envelope is not None
    assert envelope.summary == "the real one"
