"""How an execution's end is decided, and in what order."""

from __future__ import annotations

import pytest

from flowmarshal.agents.claude import ClaudeAgentAdapter
from flowmarshal.domain.agent_events import (
    AgentEventSeverity,
    AgentEventType,
    AgentResultEnvelope,
    AgentStreamEvent,
    ParsedStream,
)
from flowmarshal.domain.managed import Classification, OutcomeEvidence, classify_outcome
from flowmarshal.domain.process import ProcessOutcome
from flowmarshal.domain.runs import ExecutionOutcome, ExecutionStatus

EVIDENCE = OutcomeEvidence(
    quota_patterns=[r"usage limit"],
    auth_patterns=[r"please log ?in"],
    permission_patterns=[r"permission denied"],
    needs_input_patterns=[r"which database should i use"],
)


def stream(
    *,
    final_text: str = "",
    terminal: bool = True,
    malformed: int = 0,
    envelope: AgentResultEnvelope | None = None,
    errors: tuple[str, ...] = (),
) -> ParsedStream:
    events = [
        AgentStreamEvent(
            type=AgentEventType.AGENT_PROVIDER_ERROR,
            severity=AgentEventSeverity.ERROR,
            text=text,
        )
        for text in errors
    ]
    return ParsedStream(
        events=events,
        final_text=final_text,
        malformed_lines=malformed,
        saw_terminal_event=terminal,
        envelope=envelope,
    )


def classify(**overrides: object) -> Classification:
    values: dict[str, object] = {
        "exit_code": 0,
        "process_outcome": ProcessOutcome.COMPLETED,
        "stream": stream(),
        "evidence": EVIDENCE,
        "expected_structured": True,
    }
    values.update(overrides)
    return classify_outcome(**values)  # type: ignore[arg-type]


def test_a_clean_exit_is_a_success() -> None:
    result = classify()

    assert result.status is ExecutionStatus.SUCCEEDED
    assert result.outcome is ExecutionOutcome.SUCCESS


def test_cancellation_wins_over_everything() -> None:
    result = classify(cancelled=True, exit_code=0)

    assert result.status is ExecutionStatus.INTERRUPTED
    assert result.outcome is ExecutionOutcome.INTERRUPTED
    assert "workspace" in result.detail


def test_a_timeout_beats_a_clean_looking_stream() -> None:
    result = classify(process_outcome=ProcessOutcome.TIMED_OUT, exit_code=None)

    assert result.status is ExecutionStatus.TIMED_OUT
    assert result.outcome is ExecutionOutcome.TIMEOUT


@pytest.mark.parametrize("outcome", [ProcessOutcome.NOT_FOUND, ProcessOutcome.FAILED_TO_START])
def test_a_cli_that_never_ran_is_a_failure(outcome: ProcessOutcome) -> None:
    result = classify(process_outcome=outcome, exit_code=None)

    assert result.status is ExecutionStatus.FAILED
    assert "could not be started" in result.detail


def test_a_quota_message_is_recognised_even_on_a_zero_exit() -> None:
    """Some CLIs report a usage limit and exit cleanly."""
    result = classify(stream=stream(final_text="You have hit your usage limit for today"))

    assert result.status is ExecutionStatus.BLOCKED_QUOTA
    assert result.outcome is ExecutionOutcome.QUOTA


def test_an_auth_message_is_recognised() -> None:
    result = classify(exit_code=1, stream=stream(final_text="Please log in to continue"))

    assert result.status is ExecutionStatus.BLOCKED_PERMISSION
    assert result.outcome is ExecutionOutcome.AUTH_REQUIRED


def test_a_permission_message_is_recognised() -> None:
    result = classify(exit_code=1, stream=stream(errors=("permission denied for Edit",)))

    assert result.outcome is ExecutionOutcome.PERMISSION_REQUIRED


def test_a_question_in_the_envelope_means_needs_input() -> None:
    envelope = AgentResultEnvelope(status="needs_input", questions=["postgres or sqlite?"])

    result = classify(stream=stream(envelope=envelope))

    assert result.status is ExecutionStatus.NEEDS_INPUT
    assert result.outcome is ExecutionOutcome.NEEDS_INPUT


def test_a_recoverable_error_event_does_not_fail_a_successful_run() -> None:
    """Agents report errors they then fix. Only the ending decides."""
    result = classify(stream=stream(errors=("the test command failed; retrying",)))

    assert result.status is ExecutionStatus.SUCCEEDED


def test_unparseable_structured_output_is_a_failure_not_a_success() -> None:
    result = classify(stream=stream(terminal=False, malformed=5))

    assert result.status is ExecutionStatus.FAILED
    assert "could not be parsed" in result.detail
    assert "still in the workspace" in result.detail


def test_text_output_without_a_terminal_event_is_still_a_success() -> None:
    """A text-only CLI has no terminal event to give."""
    result = classify(expected_structured=False, stream=stream(terminal=False))

    assert result.status is ExecutionStatus.SUCCEEDED


def test_a_non_zero_exit_with_nothing_recognisable_is_a_plain_failure() -> None:
    result = classify(exit_code=3, stream=stream(final_text="something went wrong"))

    assert result.status is ExecutionStatus.FAILED
    assert "exited with code 3" in result.detail


def test_an_exit_code_can_carry_a_quota_verdict() -> None:
    evidence = OutcomeEvidence(quota_exit_codes=[7])

    result = classify(exit_code=7, evidence=evidence, stream=stream())

    assert result.outcome is ExecutionOutcome.QUOTA


def test_an_invalid_pattern_in_configuration_is_skipped_not_fatal() -> None:
    evidence = OutcomeEvidence(quota_patterns=["([unclosed", "usage limit"])

    result = classify(evidence=evidence, stream=stream(final_text="usage limit reached"))

    assert result.outcome is ExecutionOutcome.QUOTA


def test_provider_evidence_extends_the_shared_patterns() -> None:
    adapter = ClaudeAgentAdapter.__new__(ClaudeAgentAdapter)
    merged = ClaudeAgentAdapter.outcome_evidence(adapter)

    assert any("usage limit" in pattern for pattern in merged.quota_patterns)
    assert any("claude ai usage limit" in pattern for pattern in merged.quota_patterns)
