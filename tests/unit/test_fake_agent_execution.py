"""The fake agent's executable contract, and the separation from real adapters."""

from __future__ import annotations

from pathlib import Path

import pytest

from flowmarshal.agents.claude import ClaudeAgentAdapter
from flowmarshal.agents.fake import FakeAgentAdapter
from flowmarshal.application.executions import execution_from_assignment
from flowmarshal.domain.assignments import Assignment, AssignmentStatus
from flowmarshal.domain.checkpoints import AgentCheckpointContribution
from flowmarshal.domain.execution import (
    AgentExecutionRequest,
    AgentExecutionStatus,
    ExecutableAgentAdapter,
)
from flowmarshal.errors import AgentExecutionError, CheckpointError, HandoffError
from flowmarshal.processes.fake import FakeProcessRunner

WORKSPACE = Path("C:\\Repositorio Personal\\pedidos api")


def request(**overrides: object) -> AgentExecutionRequest:
    values: dict[str, object] = {
        "task_id": "FM-20260806-00000001",
        "assignment_id": "ASG-00000001",
        "execution_id": "EXE-00000001",
        "agent_id": "fake",
        "workspace": WORKSPACE,
        "briefing": "# Task\n\nDo the thing.\n",
    }
    values.update(overrides)
    return AgentExecutionRequest(**values)  # type: ignore[arg-type]


def assignment(**overrides: object) -> Assignment:
    values: dict[str, object] = {
        "assignment_id": "ASG-00000001",
        "task_id": "FM-20260806-00000001",
        "agent_id": "fake",
        "status": AssignmentStatus.RUNNING,
        "created_at": "2026-08-06T11:00:00Z",
        "updated_at": "2026-08-06T11:00:00Z",
        "execution_id": "EXE-00000001",
    }
    values.update(overrides)
    return Assignment(**values)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# The contract split
# --------------------------------------------------------------------------- #


def test_only_the_fake_agent_is_executable(fixed_clock, resolver_factory, settings_factory) -> None:
    fake = FakeAgentAdapter(clock=fixed_clock)
    claude = ClaudeAgentAdapter(
        settings_factory(executable="claude"),
        FakeProcessRunner(),
        resolver=resolver_factory({}),
    )

    assert isinstance(fake, ExecutableAgentAdapter)
    assert not isinstance(claude, ExecutableAgentAdapter)


def test_real_adapters_expose_no_execution_methods(resolver_factory, settings_factory) -> None:
    """Absent, not raising: an adapter that advertises start() and then fails is worse."""
    claude = ClaudeAgentAdapter(
        settings_factory(executable="claude"),
        FakeProcessRunner(),
        resolver=resolver_factory({}),
    )

    assert not hasattr(claude, "start")
    assert not hasattr(claude, "cancel")
    assert not hasattr(claude, "create_checkpoint_contribution")


# --------------------------------------------------------------------------- #
# start
# --------------------------------------------------------------------------- #


async def test_start_records_an_execution(fake_agent) -> None:
    execution = await fake_agent.start(request())

    assert execution.execution_id == "EXE-00000001"
    assert execution.agent_id == "fake"
    assert execution.status is AgentExecutionStatus.RUNNING
    assert execution.workspace == WORKSPACE
    assert fake_agent.started_executions == (execution,)


async def test_start_keeps_the_briefing(fake_agent) -> None:
    await fake_agent.start(request(briefing="# Contexto\n"))

    assert fake_agent.briefing_for("EXE-00000001") == "# Contexto\n"


async def test_start_can_be_made_to_fail() -> None:
    agent = FakeAgentAdapter(start_failure="usage limit reached")

    with pytest.raises(AgentExecutionError) as excinfo:
        await agent.start(request())

    assert "usage limit reached" in str(excinfo.value)
    assert agent.started_executions == ()


async def test_a_configured_delay_is_awaited() -> None:
    agent = FakeAgentAdapter(delay_seconds=0.01)

    execution = await agent.start(request())

    assert execution.execution_id == "EXE-00000001"


# --------------------------------------------------------------------------- #
# checkpoint contribution
# --------------------------------------------------------------------------- #


async def test_contribution_for_an_execution_it_started(fake_agent) -> None:
    execution = await fake_agent.start(request())

    contribution = await fake_agent.create_checkpoint_contribution(execution)

    assert contribution.agent_id == "fake"
    assert contribution.execution_id == execution.execution_id
    assert contribution.completed
    assert "started by the current process" in (contribution.notes or "")


async def test_contribution_for_a_reconstructed_execution(fake_agent) -> None:
    """Each CLI invocation is a new process, so executions arrive rebuilt from disk."""
    execution = execution_from_assignment(assignment(), WORKSPACE)

    contribution = await fake_agent.create_checkpoint_contribution(execution)

    assert contribution.execution_id == "EXE-00000001"
    assert "reconstructed from persisted state" in (contribution.notes or "")


async def test_a_configured_contribution_is_reported() -> None:
    fixed = AgentCheckpointContribution(
        agent_id="ignored",
        execution_id="ignored",
        summary="Implemente el endpoint",
        completed=["Endpoint de creacion"],
        pending=["Pruebas unitarias"],
        failed_attempts=["ReturnServiceTest falla"],
    )
    agent = FakeAgentAdapter(contribution=fixed)
    execution = await agent.start(request())

    contribution = await agent.create_checkpoint_contribution(execution)

    assert contribution.summary == "Implemente el endpoint"
    assert contribution.pending == ["Pruebas unitarias"]
    assert contribution.agent_id == "fake"
    assert contribution.execution_id == execution.execution_id


async def test_contribution_can_be_made_to_fail() -> None:
    agent = FakeAgentAdapter(checkpoint_failure="workspace vanished")
    execution = execution_from_assignment(assignment(), WORKSPACE)

    with pytest.raises(CheckpointError) as excinfo:
        await agent.create_checkpoint_contribution(execution)

    assert "workspace vanished" in str(excinfo.value)
    assert "No event was recorded" in str(excinfo.value)


# --------------------------------------------------------------------------- #
# cancel and identity
# --------------------------------------------------------------------------- #


async def test_cancel_records_the_execution(fake_agent) -> None:
    execution = await fake_agent.start(request())

    await fake_agent.cancel(execution)

    assert fake_agent.cancelled_execution_ids == (execution.execution_id,)
    assert fake_agent.started_executions == ()


async def test_the_fake_agent_can_stand_in_for_another(fixed_clock) -> None:
    """A relay needs two agents; phase 2 must test one without a real CLI."""
    agent = FakeAgentAdapter(agent_id="codex", clock=fixed_clock)

    execution = await agent.start(request(agent_id="codex"))
    probe = await agent.probe()

    assert agent.agent_id == "codex"
    assert agent.display_name == "Codex"
    assert execution.agent_id == "codex"
    assert probe.agent_id == "codex"


def test_the_fake_agent_never_needs_a_pty(fake_agent) -> None:
    assert not fake_agent.descriptor.capabilities.pty_required
    assert fake_agent.descriptor.capabilities.managed_execution


def test_reconstructing_an_unstarted_assignment_is_refused() -> None:
    never_started = assignment(execution_id=None, status=AssignmentStatus.READY)

    with pytest.raises(HandoffError) as excinfo:
        execution_from_assignment(never_started, WORKSPACE)

    assert "has never been started" in str(excinfo.value)
