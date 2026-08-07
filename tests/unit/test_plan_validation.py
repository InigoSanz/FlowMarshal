"""Plan validation: which rules block approval, and which only warn.

The severity split is the contract. An error says the plan cannot work and is
never overridable; a warning says the plan is questionable and needs an explicit
``--accept-warnings``.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from flowmarshal.domain.path_claims import PathClaim, PathClaimMode
from flowmarshal.domain.plan_validation import (
    PlanIssueCode,
    PlanValidationResult,
    PlanValidationSeverity,
)
from flowmarshal.domain.plans import (
    IntegrationPlan,
    IntegrationStrategy,
    PlanExecutionMode,
    VerificationStrategy,
)
from flowmarshal.domain.verification import VerificationCommand, VerificationSuite
from flowmarshal.planning.validator import PlanValidator

TASK_ID = "FM-20260806-00000001"
CREATED_AT = datetime(2026, 8, 6, 11, 0, tzinfo=UTC)

SUITE = VerificationSuite(
    commands=[
        VerificationCommand(name="tests", command=["pytest"]),
        VerificationCommand(name="lint", command=["ruff", "check"]),
    ]
)


@pytest.fixture
def validate(plan_document_factory):
    """Validate a document as if it were revision 1 of a real plan."""

    def run(
        document=None,
        *,
        acceptance_ids: tuple[str, ...] = ("AC-001", "AC-002"),
        suite: VerificationSuite | None = SUITE,
        known_agents: tuple[str, ...] = ("fake", "claude", "codex"),
        **factory_kwargs: object,
    ) -> PlanValidationResult:
        target = (
            document if document is not None else plan_document_factory(TASK_ID, **factory_kwargs)
        )
        revision = target.into_revision(
            plan_id="PLAN-00000001",
            revision=1,
            created_at=CREATED_AT,
            coordinator_agent="fake",
        )
        return PlanValidator().validate(
            revision,
            task_id=TASK_ID,
            acceptance_ids=acceptance_ids,
            verification=suite,
            known_agents=known_agents,
        )

    return run


def codes(result: PlanValidationResult) -> set[PlanIssueCode]:
    return {issue.code for issue in result.issues}


def severity_of(result: PlanValidationResult, code: PlanIssueCode) -> PlanValidationSeverity:
    matches = [issue.severity for issue in result.issues if issue.code is code]
    assert matches, f"{code.value} was not reported: {sorted(item.value for item in codes(result))}"
    return matches[0]


# --------------------------------------------------------------------------- #
# A plan that passes
# --------------------------------------------------------------------------- #


def clean_plan(plan_document_factory, planned_assignment_factory):
    return plan_document_factory(
        TASK_ID,
        execution_mode=PlanExecutionMode.HYBRID,
        assignments=[
            planned_assignment_factory(
                "api",
                role="backend implementation",
                owns=["src/api/**"],
                acceptance_criteria=["AC-001"],
            ),
            planned_assignment_factory(
                "web",
                role="frontend implementation",
                owns=["src/web/**"],
                acceptance_criteria=["AC-002"],
            ),
        ],
        verification=VerificationStrategy(
            required_checks=["tests"],
            assignment_checks={"api": ["tests"], "web": ["lint"]},
        ),
    )


def test_a_coherent_plan_produces_no_issues_at_all(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(clean_plan(plan_document_factory, planned_assignment_factory))

    assert result.is_clean, [issue.message for issue in result.issues]
    assert not result.has_errors


# --------------------------------------------------------------------------- #
# Structure
# --------------------------------------------------------------------------- #


def test_a_plan_for_another_task_is_an_error(validate, plan_document_factory) -> None:
    result = validate(plan_document_factory("FM-20260806-99999999"))

    assert severity_of(result, PlanIssueCode.TASK_ID_MISMATCH) is PlanValidationSeverity.ERROR


def test_an_agent_outside_the_candidates_is_an_error(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            candidate_agents=["fake"],
            assignments=[planned_assignment_factory("api", agent="codex", owns=["src/**"])],
        )
    )

    assert severity_of(result, PlanIssueCode.AGENT_NOT_A_CANDIDATE) is PlanValidationSeverity.ERROR


def test_an_unregistered_agent_is_an_error(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            candidate_agents=["ghost"],
            assignments=[planned_assignment_factory("api", agent="ghost", owns=["src/**"])],
        )
    )

    assert severity_of(result, PlanIssueCode.AGENT_NOT_REGISTERED) is PlanValidationSeverity.ERROR


def test_an_assignment_without_deliverables_is_only_a_warning(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            assignments=[
                planned_assignment_factory(
                    "api",
                    owns=["src/**"],
                    deliverables=[],
                    acceptance_criteria=["AC-001", "AC-002"],
                )
            ],
        )
    )

    assert severity_of(result, PlanIssueCode.NO_DELIVERABLES) is PlanValidationSeverity.WARNING


# --------------------------------------------------------------------------- #
# Dependencies
# --------------------------------------------------------------------------- #


def test_a_cycle_is_an_error(validate, plan_document_factory, planned_assignment_factory) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            execution_mode=PlanExecutionMode.SEQUENTIAL,
            assignments=[
                planned_assignment_factory("api", depends_on=["web"], owns=["src/api/**"]),
                planned_assignment_factory("web", depends_on=["api"], owns=["src/web/**"]),
            ],
        )
    )

    assert severity_of(result, PlanIssueCode.DEPENDENCY_CYCLE) is PlanValidationSeverity.ERROR


def test_an_unknown_dependency_is_an_error(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            assignments=[planned_assignment_factory("web", depends_on=["api"], owns=["src/**"])],
        )
    )

    assert severity_of(result, PlanIssueCode.DEPENDENCY_NOT_FOUND) is PlanValidationSeverity.ERROR


# --------------------------------------------------------------------------- #
# Path ownership
# --------------------------------------------------------------------------- #


def test_two_owners_of_the_same_tree_is_an_error(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            execution_mode=PlanExecutionMode.PARALLEL,
            assignments=[
                planned_assignment_factory("api", owns=["src/api/**"]),
                planned_assignment_factory("tests", owns=["src/api/orders.py"]),
            ],
        )
    )

    assert severity_of(result, PlanIssueCode.PATH_OWNER_CONFLICT) is PlanValidationSeverity.ERROR


def test_an_uncertain_overlap_is_a_warning_not_a_refusal(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    """The analyser refuses to guess, and says so where the user can see it."""
    result = validate(
        plan_document_factory(
            TASK_ID,
            execution_mode=PlanExecutionMode.PARALLEL,
            assignments=[
                planned_assignment_factory(
                    "left", owns=["src/*/handlers/*.py"], acceptance_criteria=["AC-001"]
                ),
                planned_assignment_factory(
                    "right", owns=["src/api/**/*.py"], acceptance_criteria=["AC-002"]
                ),
            ],
            verification=VerificationStrategy(required_checks=["tests"]),
        )
    )

    assert (
        severity_of(result, PlanIssueCode.PATH_OVERLAP_UNCERTAIN) is PlanValidationSeverity.WARNING
    )
    assert not result.has_errors


def test_a_shared_scope_is_a_warning(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    shared = PathClaim(pattern="src/api/**", mode=PathClaimMode.SHARED)
    left = planned_assignment_factory("api", owns=["src/api/**"])
    right = planned_assignment_factory("web").model_copy(update={"path_claims": [shared]})

    result = validate(
        plan_document_factory(
            TASK_ID, execution_mode=PlanExecutionMode.PARALLEL, assignments=[left, right]
        )
    )

    assert severity_of(result, PlanIssueCode.PATH_SHARED_SCOPE) is PlanValidationSeverity.WARNING


def test_reading_what_another_assignment_writes_is_only_information(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            execution_mode=PlanExecutionMode.PARALLEL,
            assignments=[
                planned_assignment_factory(
                    "api", owns=["src/api/**"], acceptance_criteria=["AC-001"]
                ),
                planned_assignment_factory(
                    "web",
                    owns=["src/web/**"],
                    reads=["src/api/**"],
                    acceptance_criteria=["AC-002"],
                ),
            ],
            verification=VerificationStrategy(required_checks=["tests"]),
        )
    )

    assert (
        severity_of(result, PlanIssueCode.PATH_WRITE_OVER_READ_ONLY) is PlanValidationSeverity.INFO
    )
    assert not result.has_errors


def test_claiming_no_paths_at_all_is_a_warning_when_there_are_several_assignments(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            execution_mode=PlanExecutionMode.PARALLEL,
            assignments=[
                planned_assignment_factory("api"),
                planned_assignment_factory("web"),
            ],
        )
    )

    assert severity_of(result, PlanIssueCode.NO_PATH_CLAIMS) is PlanValidationSeverity.WARNING


# --------------------------------------------------------------------------- #
# Acceptance coverage
# --------------------------------------------------------------------------- #


def test_an_uncovered_criterion_is_an_error_without_a_final_check(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            assignments=[
                planned_assignment_factory("api", owns=["src/**"], acceptance_criteria=["AC-001"])
            ],
            verification=VerificationStrategy(),
        )
    )

    assert severity_of(result, PlanIssueCode.ACCEPTANCE_NOT_COVERED) is PlanValidationSeverity.ERROR


def test_an_uncovered_criterion_is_a_warning_when_a_final_check_would_catch_it(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            assignments=[
                planned_assignment_factory(
                    "api", role="review", owns=["src/**"], acceptance_criteria=["AC-001"]
                )
            ],
            verification=VerificationStrategy(required_checks=["tests"]),
        )
    )

    assert (
        severity_of(result, PlanIssueCode.ACCEPTANCE_NOT_COVERED) is PlanValidationSeverity.WARNING
    )


def test_a_criterion_the_task_does_not_define_is_an_error(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            assignments=[
                planned_assignment_factory(
                    "api", owns=["src/**"], acceptance_criteria=["AC-001", "AC-002", "AC-404"]
                )
            ],
        )
    )

    assert severity_of(result, PlanIssueCode.ACCEPTANCE_UNKNOWN) is PlanValidationSeverity.ERROR


def test_a_criterion_covered_only_by_documentation_is_a_warning(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            assignments=[
                planned_assignment_factory(
                    "notes",
                    role="documentation",
                    owns=["docs/**"],
                    acceptance_criteria=["AC-001", "AC-002"],
                )
            ],
            verification=VerificationStrategy(required_checks=["tests"]),
        )
    )

    assert (
        severity_of(result, PlanIssueCode.ACCEPTANCE_DOCUMENTATION_ONLY)
        is PlanValidationSeverity.WARNING
    )


def test_a_task_without_criteria_is_reported_as_information(
    validate, plan_document_factory
) -> None:
    result = validate(plan_document_factory(TASK_ID), acceptance_ids=())

    assert severity_of(result, PlanIssueCode.NO_ACCEPTANCE_CRITERIA) is PlanValidationSeverity.INFO


# --------------------------------------------------------------------------- #
# Verification
# --------------------------------------------------------------------------- #


def test_naming_a_check_the_project_does_not_define_is_an_error(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            assignments=[
                planned_assignment_factory(
                    "api", owns=["src/**"], acceptance_criteria=["AC-001", "AC-002"]
                )
            ],
            verification=VerificationStrategy(required_checks=["does-not-exist"]),
        )
    )

    assert (
        severity_of(result, PlanIssueCode.VERIFICATION_CHECK_NOT_FOUND)
        is PlanValidationSeverity.ERROR
    )


def test_checks_declared_for_an_unknown_assignment_are_an_error(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            assignments=[
                planned_assignment_factory(
                    "api", owns=["src/**"], acceptance_criteria=["AC-001", "AC-002"]
                )
            ],
            verification=VerificationStrategy(
                required_checks=["tests"], assignment_checks={"ghost": ["tests"]}
            ),
        )
    )

    assert (
        severity_of(result, PlanIssueCode.VERIFICATION_CHECK_FOR_UNKNOWN_ASSIGNMENT)
        is PlanValidationSeverity.ERROR
    )


def test_naming_checks_without_a_suite_at_all_is_an_error(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            assignments=[
                planned_assignment_factory(
                    "api", owns=["src/**"], acceptance_criteria=["AC-001", "AC-002"]
                )
            ],
            verification=VerificationStrategy(required_checks=["tests"]),
        ),
        suite=None,
    )

    assert (
        severity_of(result, PlanIssueCode.VERIFICATION_SUITE_MISSING)
        is PlanValidationSeverity.ERROR
    )


def test_a_project_without_a_suite_is_warned_about_once(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            assignments=[
                planned_assignment_factory(
                    "api", role="review", owns=["src/**"], acceptance_criteria=["AC-001", "AC-002"]
                )
            ],
        ),
        suite=None,
    )

    assert (
        severity_of(result, PlanIssueCode.VERIFICATION_SUITE_MISSING)
        is PlanValidationSeverity.WARNING
    )
    assert not result.has_errors


def test_an_implementation_without_its_own_check_is_a_warning(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            assignments=[
                planned_assignment_factory(
                    "api",
                    role="backend implementation",
                    owns=["src/**"],
                    acceptance_criteria=["AC-001", "AC-002"],
                )
            ],
            verification=VerificationStrategy(required_checks=["tests"]),
        )
    )

    assert (
        severity_of(result, PlanIssueCode.VERIFICATION_ASSIGNMENT_UNCHECKED)
        is PlanValidationSeverity.WARNING
    )


def test_no_final_verification_at_all_is_a_warning(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            assignments=[
                planned_assignment_factory(
                    "api",
                    role="review",
                    owns=["src/**"],
                    acceptance_criteria=["AC-001", "AC-002"],
                )
            ],
        )
    )

    assert (
        severity_of(result, PlanIssueCode.VERIFICATION_NO_FINAL_CHECK)
        is PlanValidationSeverity.WARNING
    )


# --------------------------------------------------------------------------- #
# Integration
# --------------------------------------------------------------------------- #


def test_an_integration_order_naming_an_unknown_assignment_is_an_error(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            assignments=[
                planned_assignment_factory(
                    "api", owns=["src/**"], acceptance_criteria=["AC-001", "AC-002"]
                )
            ],
            integration=IntegrationPlan(order=["api", "ghost"]),
        )
    )

    assert (
        severity_of(result, PlanIssueCode.INTEGRATION_UNKNOWN_ASSIGNMENT)
        is PlanValidationSeverity.ERROR
    )


def test_integrating_before_a_dependency_is_an_error(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            execution_mode=PlanExecutionMode.SEQUENTIAL,
            assignments=[
                planned_assignment_factory("api", owns=["src/api/**"]),
                planned_assignment_factory("web", depends_on=["api"], owns=["src/web/**"]),
            ],
            integration=IntegrationPlan(order=["web", "api"]),
        )
    )

    assert (
        severity_of(result, PlanIssueCode.INTEGRATION_ORDER_VIOLATES_DEPENDENCIES)
        is PlanValidationSeverity.ERROR
    )


def test_an_incomplete_integration_order_is_a_warning(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            execution_mode=PlanExecutionMode.PARALLEL,
            assignments=[
                planned_assignment_factory("api", owns=["src/api/**"]),
                planned_assignment_factory("web", owns=["src/web/**"]),
            ],
            integration=IntegrationPlan(order=["api"]),
        )
    )

    assert (
        severity_of(result, PlanIssueCode.INTEGRATION_ORDER_INCOMPLETE)
        is PlanValidationSeverity.WARNING
    )


def test_manual_integration_without_a_reason_is_a_warning(validate, plan_document_factory) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID, integration=IntegrationPlan(strategy=IntegrationStrategy.MANUAL)
        )
    )

    assert (
        severity_of(result, PlanIssueCode.INTEGRATION_MANUAL_WITHOUT_RATIONALE)
        is PlanValidationSeverity.WARNING
    )


def test_promising_automatic_conflict_resolution_is_flagged(
    validate, plan_document_factory
) -> None:
    """FlowMarshal never resolves conflicts by itself, so a plan may not claim it does."""
    result = validate(
        plan_document_factory(
            TASK_ID,
            integration=IntegrationPlan(
                order=["implementation"],
                notes="Conflicts will be resolved automatically during the merge.",
            ),
        )
    )

    assert (
        severity_of(result, PlanIssueCode.INTEGRATION_CLAIMS_AUTOMATIC_CONFLICT_RESOLUTION)
        is PlanValidationSeverity.WARNING
    )


# --------------------------------------------------------------------------- #
# Coherence
# --------------------------------------------------------------------------- #


def test_single_mode_with_several_assignments_is_an_error(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            execution_mode=PlanExecutionMode.SINGLE,
            assignments=[
                planned_assignment_factory("api", owns=["src/api/**"]),
                planned_assignment_factory("web", owns=["src/web/**"]),
            ],
        )
    )

    assert (
        severity_of(result, PlanIssueCode.STRATEGY_DISAGREES_WITH_GRAPH)
        is PlanValidationSeverity.ERROR
    )


def test_parallel_mode_with_a_levelled_graph_is_a_warning(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            execution_mode=PlanExecutionMode.PARALLEL,
            assignments=[
                planned_assignment_factory("api", owns=["src/api/**"]),
                planned_assignment_factory("web", depends_on=["api"], owns=["src/web/**"]),
            ],
        )
    )

    assert (
        severity_of(result, PlanIssueCode.STRATEGY_DISAGREES_WITH_GRAPH)
        is PlanValidationSeverity.WARNING
    )


def test_an_overloaded_agent_is_a_warning(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            execution_mode=PlanExecutionMode.PARALLEL,
            assignments=[
                planned_assignment_factory(f"part-{index}", owns=[f"src/part{index}/**"])
                for index in range(4)
            ],
        )
    )

    assert severity_of(result, PlanIssueCode.AGENT_OVERLOADED) is PlanValidationSeverity.WARNING


def test_more_implementers_than_independent_scopes_is_a_warning(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            execution_mode=PlanExecutionMode.PARALLEL,
            candidate_agents=["fake", "codex"],
            assignments=[
                planned_assignment_factory(
                    "api", role="backend implementation", owns=["src/api/**"]
                ),
                planned_assignment_factory(
                    "api-extra",
                    agent="codex",
                    role="backend implementation",
                    owns=["src/api/handlers/**"],
                ),
            ],
        )
    )

    assert (
        severity_of(result, PlanIssueCode.MORE_IMPLEMENTERS_THAN_INDEPENDENT_SCOPES)
        is PlanValidationSeverity.WARNING
    )


def test_the_report_partitions_issues_by_severity(
    validate, plan_document_factory, planned_assignment_factory
) -> None:
    result = validate(
        plan_document_factory(
            TASK_ID,
            execution_mode=PlanExecutionMode.SINGLE,
            assignments=[
                planned_assignment_factory("api", owns=["src/api/**"], deliverables=[]),
                planned_assignment_factory("web", owns=["src/web/**"]),
            ],
        )
    )

    assert result.has_errors
    assert len(result.issues) == len(result.errors) + len(result.warnings) + len(result.infos)
    assert PlanIssueCode.STRATEGY_DISAGREES_WITH_GRAPH in {item.code for item in result.errors}
    assert PlanIssueCode.NO_DELIVERABLES in {item.code for item in result.warnings}
