"""The planning contract, and the only adapter that implements it."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from flowmarshal.agents.claude import ClaudeAgentAdapter
from flowmarshal.agents.fake import FakeAgentAdapter, build_default_plan_document
from flowmarshal.config.models import AgentSettings
from flowmarshal.domain.execution import ExecutableAgentAdapter
from flowmarshal.domain.planning import (
    PlanningAgentAdapter,
    PlanningContext,
    PlanningRequest,
    PlanningResponse,
)
from flowmarshal.domain.plans import PlanExecutionMode
from flowmarshal.errors import AgentCannotPlanError, PlanningError
from flowmarshal.processes.fake import FakeProcessRunner

COLLECTED_AT = datetime(2026, 8, 6, 11, 0, tzinfo=UTC)
TASK_ID = "FM-20260806-00000001"


def context(**overrides: object) -> PlanningContext:
    values = {
        "task_id": TASK_ID,
        "title": "Gestion de devoluciones",
        "acceptance_criteria": ["AC-001 La operacion se persiste", "AC-002 Existen pruebas"],
        "repository_root": Path("C:/repo"),
        "collected_at": COLLECTED_AT,
        "verification_check_names": ["tests", "lint"],
    }
    values.update(overrides)
    return PlanningContext(**values)


def request(**overrides: object) -> PlanningRequest:
    values: dict[str, object] = {
        "task_id": TASK_ID,
        "context": context(),
        "candidate_agents": ["fake"],
    }
    values.update(overrides)
    return PlanningRequest(**values)


# --------------------------------------------------------------------------- #
# Which agents can plan
# --------------------------------------------------------------------------- #


def test_the_fake_agent_implements_all_three_contracts(fake_agent) -> None:
    assert isinstance(fake_agent, PlanningAgentAdapter)
    assert isinstance(fake_agent, ExecutableAgentAdapter)


async def test_a_real_cli_agent_plans_only_when_its_probe_allows_it(resolver_factory) -> None:
    """Phase 5 gave the real adapters the planning contract (ADR-0012).

    Implementing it is not the same as being able to use it: with the CLI
    absent, the probe finds nothing and planning is refused rather than
    attempted.
    """
    adapter = ClaudeAgentAdapter(
        AgentSettings(executable="claude"),
        FakeProcessRunner(),
        resolver=resolver_factory({}),
    )

    assert isinstance(adapter, PlanningAgentAdapter)
    with pytest.raises(AgentCannotPlanError):
        await adapter.propose_plan(request())


# --------------------------------------------------------------------------- #
# The default proposal
# --------------------------------------------------------------------------- #


async def test_the_default_proposal_is_the_simplest_valid_plan(fake_agent) -> None:
    response = await fake_agent.propose_plan(request())
    document = response.document

    assert document.task_id == TASK_ID
    assert [item.key for item in document.assignments] == ["implementation"]
    assert document.strategy.execution_mode is PlanExecutionMode.SINGLE
    assert document.assignments[0].agent == "fake"
    assert response.rationale is not None


def test_the_default_proposal_references_the_criterion_ids_not_their_text() -> None:
    document = build_default_plan_document(request())

    assert document.assignments[0].acceptance_criteria == ["AC-001", "AC-002"]


def test_the_default_proposal_only_names_checks_the_project_defines() -> None:
    without_checks = build_default_plan_document(
        request(context=context(verification_check_names=[]))
    )
    with_checks = build_default_plan_document(request())

    assert without_checks.verification.required_checks == []
    assert without_checks.verification.assignment_checks == {}
    assert with_checks.verification.required_checks == ["tests"]


def test_the_planner_generates_no_identifiers_of_its_own(fake_agent) -> None:
    """A plan id from outside could overwrite another plan's history."""
    document = build_default_plan_document(request())

    assert document.plan_id is None
    assert document.revision is None
    assert document.digest is None


async def test_a_configured_response_is_returned_unchanged(
    fixed_clock, plan_document_factory
) -> None:
    prepared = PlanningResponse(document=plan_document_factory(TASK_ID), rationale="fixed")
    adapter = FakeAgentAdapter(clock=fixed_clock, planning_response=prepared)

    assert await adapter.propose_plan(request()) is prepared


async def test_a_planner_that_fails_raises_rather_than_inventing_a_plan(fixed_clock) -> None:
    adapter = FakeAgentAdapter(clock=fixed_clock, planning_failure="the model timed out")

    with pytest.raises(PlanningError, match="timed out"):
        await adapter.propose_plan(request())


async def test_planning_touches_neither_the_filesystem_nor_a_process(fake_agent) -> None:
    """The repository root in the context does not even have to exist."""
    response = await fake_agent.propose_plan(
        request(context=context(repository_root=Path("C:/does/not/exist")))
    )

    assert response.document.assignments
    assert fake_agent.started_executions == ()
