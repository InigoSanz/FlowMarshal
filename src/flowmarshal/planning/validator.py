"""Plan validation.

Composed of small independent checkers rather than one long function, so a new
rule is a new function and each can be tested on its own.

Severity is a deliberate judgement, not a formality:

``ERROR``
    The plan describes something that cannot work, or that would let two agents
    fight over the same files. Approval is refused and no flag overrides it.
``WARNING``
    The plan is workable but questionable. Approval needs ``--accept-warnings``.
``INFO``
    Worth reading, blocks nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from itertools import combinations

from flowmarshal.domain.path_claims import OverlapKind, PathClaimMode, classify_overlap
from flowmarshal.domain.plan_validation import (
    PlanIssueCode,
    PlanValidationIssue,
    PlanValidationResult,
    PlanValidationSeverity,
)
from flowmarshal.domain.plans import (
    PLAN_SCHEMA_VERSION,
    IntegrationStrategy,
    PlanExecutionMode,
    PlannedAssignment,
    PlanRevisionContent,
)
from flowmarshal.domain.verification import VerificationSuite
from flowmarshal.planning.dag import DependencyGraph, analyse_dependencies

__all__ = ["PlanValidationInput", "PlanValidator"]

#: More assignments than this on one agent and the parallelism is theatre.
MAX_ASSIGNMENTS_PER_AGENT = 3

#: Beyond this, "covered by many assignments" means "owned by nobody".
MAX_ASSIGNMENTS_PER_CRITERION = 3

#: Roles that produce documents rather than working software.
DOCUMENTATION_ROLE_HINTS = ("doc", "spec", "write-up")

#: Roles that change the product, used to judge whether the split is justified.
IMPLEMENTATION_ROLE_HINTS = ("implement", "backend", "frontend", "fix", "build", "develop")

#: Phrases that would promise something FlowMarshal deliberately never does.
_AUTOMATIC_CONFLICT_CLAIMS = (
    "resolve conflicts automatically",
    "automatic conflict resolution",
    "auto-resolve conflicts",
    "conflicts will be resolved automatically",
    "resuelve conflictos automaticamente",
    "resolucion automatica de conflictos",
)


@dataclass(frozen=True, slots=True)
class PlanValidationInput:
    """Everything a checker may look at.

    Assembled by the application layer; the checkers themselves do no I/O.
    """

    revision: PlanRevisionContent
    task_id: str
    acceptance_ids: tuple[str, ...]
    verification: VerificationSuite | None
    known_agents: tuple[str, ...]
    graph: DependencyGraph

    @property
    def assignments(self) -> list[PlannedAssignment]:
        """Planned assignments of the revision under validation."""
        return self.revision.assignments


Checker = Callable[[PlanValidationInput], Iterator[PlanValidationIssue]]


def _issue(
    code: PlanIssueCode,
    severity: PlanValidationSeverity,
    message: str,
    *,
    location: str = "",
    related: Sequence[str] = (),
    suggestion: str | None = None,
) -> PlanValidationIssue:
    return PlanValidationIssue(
        code=code,
        severity=severity,
        message=message,
        location=location,
        related_assignments=list(related),
        suggestion=suggestion,
    )


# --------------------------------------------------------------------------- #
# Structure
# --------------------------------------------------------------------------- #


def check_structure(data: PlanValidationInput) -> Iterator[PlanValidationIssue]:
    """Schema, identity and the agents the plan names."""
    revision = data.revision

    if revision.schema_version != PLAN_SCHEMA_VERSION:
        yield _issue(
            PlanIssueCode.UNSUPPORTED_SCHEMA,
            PlanValidationSeverity.ERROR,
            f"plan schema_version {revision.schema_version} is not supported "
            f"(this build reads version {PLAN_SCHEMA_VERSION})",
            location="schema_version",
            suggestion="Upgrade FlowMarshal rather than editing the file.",
        )

    if revision.task_id != data.task_id:
        yield _issue(
            PlanIssueCode.TASK_ID_MISMATCH,
            PlanValidationSeverity.ERROR,
            f"the plan targets task {revision.task_id}, not {data.task_id}",
            location="task_id",
            suggestion="A plan belongs to one task; import it under the right one.",
        )

    candidates = set(revision.candidate_agents)
    for item in revision.assignments:
        location = f"assignments.{item.key}.agent"
        if candidates and item.agent not in candidates:
            yield _issue(
                PlanIssueCode.AGENT_NOT_A_CANDIDATE,
                PlanValidationSeverity.ERROR,
                f"assignment {item.key!r} uses agent {item.agent!r}, which is not among the "
                f"candidates ({', '.join(sorted(candidates))})",
                location=location,
                related=[item.key],
                suggestion="Add the agent to candidate_agents, or use one that is listed.",
            )
        if data.known_agents and item.agent not in data.known_agents:
            yield _issue(
                PlanIssueCode.AGENT_NOT_REGISTERED,
                PlanValidationSeverity.ERROR,
                f"agent {item.agent!r} is not registered. Known agents: "
                f"{', '.join(data.known_agents)}",
                location=location,
                related=[item.key],
                suggestion="Run 'flowmarshal agent list' to see the configured agents.",
            )
        if not item.deliverables:
            yield _issue(
                PlanIssueCode.NO_DELIVERABLES,
                PlanValidationSeverity.WARNING,
                f"assignment {item.key!r} declares no deliverables, so there is nothing "
                f"concrete to judge it finished by",
                location=f"assignments.{item.key}.deliverables",
                related=[item.key],
                suggestion="List what the assignment must produce.",
            )


# --------------------------------------------------------------------------- #
# Dependencies
# --------------------------------------------------------------------------- #


def check_dependencies(data: PlanValidationInput) -> Iterator[PlanValidationIssue]:
    """References, cycles and whether an order exists at all."""
    for key, dependency in data.graph.missing:
        yield _issue(
            PlanIssueCode.DEPENDENCY_NOT_FOUND,
            PlanValidationSeverity.ERROR,
            f"assignment {key!r} depends on {dependency!r}, which no assignment defines",
            location=f"assignments.{key}.depends_on",
            related=[key],
            suggestion=f"Available keys: {', '.join(data.revision.keys)}.",
        )

    if data.graph.cycle is not None:
        path = " -> ".join(data.graph.cycle)
        yield _issue(
            PlanIssueCode.DEPENDENCY_CYCLE,
            PlanValidationSeverity.ERROR,
            f"the dependencies form a cycle: {path}",
            location="assignments.*.depends_on",
            related=list(dict.fromkeys(data.graph.cycle)),
            suggestion="Break the cycle: one of these assignments must be able to start first.",
        )


# --------------------------------------------------------------------------- #
# Path ownership
# --------------------------------------------------------------------------- #


def check_path_ownership(data: PlanValidationInput) -> Iterator[PlanValidationIssue]:
    """Whether two assignments would be editing the same files."""
    assignments = data.assignments
    writers = {PathClaimMode.OWNER, PathClaimMode.SHARED}

    if len(assignments) > 1:
        for item in assignments:
            if not item.path_claims:
                yield _issue(
                    PlanIssueCode.NO_PATH_CLAIMS,
                    PlanValidationSeverity.WARNING,
                    f"assignment {item.key!r} claims no paths, so FlowMarshal cannot tell "
                    f"whether it overlaps with the others",
                    location=f"assignments.{item.key}.path_claims",
                    related=[item.key],
                    suggestion="Declare the scope the assignment is responsible for.",
                )

    for left, right in combinations(assignments, 2):
        for left_index, left_claim in enumerate(left.path_claims):
            for right_claim in right.path_claims:
                overlap = classify_overlap(left_claim.scope, right_claim.scope)
                if overlap is OverlapKind.NONE:
                    continue

                location = f"assignments.{left.key}.path_claims[{left_index}]"
                related = [left.key, right.key]
                both_write = left_claim.mode in writers and right_claim.mode in writers

                if not both_write:
                    if overlap is OverlapKind.CERTAIN:
                        reader, writer = (
                            (left, right)
                            if left_claim.mode is PathClaimMode.READ_ONLY
                            else (right, left)
                        )
                        yield _issue(
                            PlanIssueCode.PATH_WRITE_OVER_READ_ONLY,
                            PlanValidationSeverity.INFO,
                            f"{reader.key!r} reads {left_claim.pattern!r}, which {writer.key!r} "
                            f"modifies; it must not write there",
                            location=location,
                            related=related,
                        )
                    continue

                if overlap is OverlapKind.UNCERTAIN:
                    yield _issue(
                        PlanIssueCode.PATH_OVERLAP_UNCERTAIN,
                        PlanValidationSeverity.WARNING,
                        f"{left_claim.pattern!r} ({left.key}) and {right_claim.pattern!r} "
                        f"({right.key}) may overlap; the wildcards are too involved to be sure",
                        location=location,
                        related=related,
                        suggestion="Narrow the patterns so the scopes are clearly separate.",
                    )
                elif (
                    left_claim.mode is PathClaimMode.OWNER
                    and right_claim.mode is PathClaimMode.OWNER
                ):
                    yield _issue(
                        PlanIssueCode.PATH_OWNER_CONFLICT,
                        PlanValidationSeverity.ERROR,
                        f"{left_claim.pattern!r} is owned by both {left.key!r} and "
                        f"{right.key!r} (via {right_claim.pattern!r})",
                        location=location,
                        related=related,
                        suggestion="Give one assignment ownership, or mark the scope SHARED.",
                    )
                else:
                    yield _issue(
                        PlanIssueCode.PATH_SHARED_SCOPE,
                        PlanValidationSeverity.WARNING,
                        f"{left.key!r} and {right.key!r} both write {left_claim.pattern!r}; "
                        f"a shared scope is a conflict waiting to happen",
                        location=location,
                        related=related,
                        suggestion="Sequence them with a dependency, or split the scope.",
                    )


# --------------------------------------------------------------------------- #
# Acceptance coverage
# --------------------------------------------------------------------------- #


def check_acceptance_coverage(data: PlanValidationInput) -> Iterator[PlanValidationIssue]:
    """Whether every acceptance criterion is somebody's job."""
    known = set(data.acceptance_ids)

    if not known:
        yield _issue(
            PlanIssueCode.NO_ACCEPTANCE_CRITERIA,
            PlanValidationSeverity.INFO,
            "the task declares no acceptance criteria, so coverage cannot be checked",
            location="task.acceptance_criteria",
            suggestion="Add criteria to the task so a plan can be judged against them.",
        )
        return

    coverage: dict[str, list[str]] = {identifier: [] for identifier in data.acceptance_ids}

    for item in data.assignments:
        for index, identifier in enumerate(item.acceptance_criteria):
            if identifier not in known:
                yield _issue(
                    PlanIssueCode.ACCEPTANCE_UNKNOWN,
                    PlanValidationSeverity.ERROR,
                    f"assignment {item.key!r} references {identifier!r}, which the task does "
                    f"not define. Known: {', '.join(data.acceptance_ids)}",
                    location=f"assignments.{item.key}.acceptance_criteria[{index}]",
                    related=[item.key],
                )
                continue
            coverage[identifier].append(item.key)

    has_final_verification = bool(data.revision.verification.required_checks)

    for identifier, owners in coverage.items():
        if not owners:
            if has_final_verification:
                yield _issue(
                    PlanIssueCode.ACCEPTANCE_NOT_COVERED,
                    PlanValidationSeverity.WARNING,
                    f"{identifier} is not claimed by any assignment; only the final "
                    f"verification would catch it",
                    location="assignments.*.acceptance_criteria",
                    suggestion=f"Assign {identifier} to whichever assignment delivers it.",
                )
            else:
                yield _issue(
                    PlanIssueCode.ACCEPTANCE_NOT_COVERED,
                    PlanValidationSeverity.ERROR,
                    f"{identifier} is not covered by any assignment or final verification",
                    location="assignments.*.acceptance_criteria",
                    suggestion=f"Assign {identifier} to an assignment, or add a required check.",
                )
            continue

        if len(owners) > MAX_ASSIGNMENTS_PER_CRITERION:
            yield _issue(
                PlanIssueCode.ACCEPTANCE_OVER_COVERED,
                PlanValidationSeverity.WARNING,
                f"{identifier} is claimed by {len(owners)} assignments "
                f"({', '.join(owners)}); shared responsibility usually means none",
                location="assignments.*.acceptance_criteria",
                related=owners,
            )

        if all(_is_documentation(data.revision.assignment(key)) for key in owners):
            yield _issue(
                PlanIssueCode.ACCEPTANCE_DOCUMENTATION_ONLY,
                PlanValidationSeverity.WARNING,
                f"{identifier} is only covered by documentation work ({', '.join(owners)}); "
                f"nothing will implement it",
                location="assignments.*.acceptance_criteria",
                related=owners,
            )


def _is_documentation(assignment: PlannedAssignment | None) -> bool:
    if assignment is None:  # pragma: no cover - keys come from the same revision
        return False
    role = assignment.role.lower()
    return any(hint in role for hint in DOCUMENTATION_ROLE_HINTS)


def _is_implementation(assignment: PlannedAssignment) -> bool:
    role = assignment.role.lower()
    return any(hint in role for hint in IMPLEMENTATION_ROLE_HINTS)


# --------------------------------------------------------------------------- #
# Verification
# --------------------------------------------------------------------------- #


def check_verification(data: PlanValidationInput) -> Iterator[PlanValidationIssue]:
    """Whether the checks the plan names actually exist."""
    strategy = data.revision.verification
    suite = data.verification

    if suite is None:
        if strategy.required_checks or strategy.assignment_checks:
            yield _issue(
                PlanIssueCode.VERIFICATION_SUITE_MISSING,
                PlanValidationSeverity.ERROR,
                "the plan names verification checks but the project has no "
                ".flowmarshal/verification.yaml",
                location="verification",
                suggestion="Run 'flowmarshal init' in the repository, or drop the checks.",
            )
        else:
            yield _issue(
                PlanIssueCode.VERIFICATION_SUITE_MISSING,
                PlanValidationSeverity.WARNING,
                "the project has no .flowmarshal/verification.yaml, so nothing can prove the "
                "work is finished",
                location="verification",
                suggestion="Run 'flowmarshal init' and describe how to verify the project.",
            )
        return

    available = {command.name for command in suite.commands}
    keys = set(data.revision.keys)

    if not strategy.required_checks:
        yield _issue(
            PlanIssueCode.VERIFICATION_NO_FINAL_CHECK,
            PlanValidationSeverity.WARNING,
            "the plan declares no final verification, so completion would rest on what the "
            "agents say about themselves",
            location="verification.required_checks",
            suggestion=f"Available checks: {', '.join(sorted(available)) or '(none defined)'}.",
        )

    for index, name in enumerate(strategy.required_checks):
        if name not in available:
            yield _issue(
                PlanIssueCode.VERIFICATION_CHECK_NOT_FOUND,
                PlanValidationSeverity.ERROR,
                f"required check {name!r} is not defined in .flowmarshal/verification.yaml",
                location=f"verification.required_checks[{index}]",
                suggestion=f"Defined checks: {', '.join(sorted(available)) or '(none)'}.",
            )

    for key, names in strategy.assignment_checks.items():
        if key not in keys:
            yield _issue(
                PlanIssueCode.VERIFICATION_CHECK_FOR_UNKNOWN_ASSIGNMENT,
                PlanValidationSeverity.ERROR,
                f"verification is declared for {key!r}, which is not an assignment in this plan",
                location=f"verification.assignment_checks.{key}",
                suggestion=f"Assignment keys: {', '.join(data.revision.keys)}.",
            )
            continue
        for name in names:
            if name not in available:
                yield _issue(
                    PlanIssueCode.VERIFICATION_CHECK_NOT_FOUND,
                    PlanValidationSeverity.ERROR,
                    f"check {name!r} for assignment {key!r} is not defined in "
                    f".flowmarshal/verification.yaml",
                    location=f"verification.assignment_checks.{key}",
                    related=[key],
                )

    for item in data.assignments:
        if _is_implementation(item) and not strategy.assignment_checks.get(item.key):
            yield _issue(
                PlanIssueCode.VERIFICATION_ASSIGNMENT_UNCHECKED,
                PlanValidationSeverity.WARNING,
                f"assignment {item.key!r} changes the product but declares no verification",
                location=f"verification.assignment_checks.{item.key}",
                related=[item.key],
                suggestion="Name a check that proves this assignment worked.",
            )


# --------------------------------------------------------------------------- #
# Integration
# --------------------------------------------------------------------------- #


def check_integration(data: PlanValidationInput) -> Iterator[PlanValidationIssue]:
    """Whether the declared integration order is even possible.

    Nothing is merged here. Phase 7 executes this; phase 4 only checks that what
    the plan promises is coherent.
    """
    integration = data.revision.integration
    keys = set(data.revision.keys)
    seen: set[str] = set()

    for index, key in enumerate(integration.order):
        location = f"integration.order[{index}]"
        if key not in keys:
            yield _issue(
                PlanIssueCode.INTEGRATION_UNKNOWN_ASSIGNMENT,
                PlanValidationSeverity.ERROR,
                f"the integration order names {key!r}, which is not an assignment in this plan",
                location=location,
                suggestion=f"Assignment keys: {', '.join(data.revision.keys)}.",
            )
        elif key in seen:
            yield _issue(
                PlanIssueCode.INTEGRATION_DUPLICATE_ENTRY,
                PlanValidationSeverity.ERROR,
                f"{key!r} appears twice in the integration order",
                location=location,
                related=[key],
            )
        seen.add(key)

    if integration.order:
        position = {key: index for index, key in enumerate(integration.order)}
        for item in data.assignments:
            if item.key not in position:
                continue
            for dependency in item.depends_on:
                if dependency in position and position[dependency] > position[item.key]:
                    yield _issue(
                        PlanIssueCode.INTEGRATION_ORDER_VIOLATES_DEPENDENCIES,
                        PlanValidationSeverity.ERROR,
                        f"{item.key!r} is integrated before {dependency!r}, which it depends on",
                        location="integration.order",
                        related=[item.key, dependency],
                        suggestion="Integrate dependencies first.",
                    )

        missing = [key for key in data.revision.keys if key not in seen]
        if missing:
            yield _issue(
                PlanIssueCode.INTEGRATION_ORDER_INCOMPLETE,
                PlanValidationSeverity.WARNING,
                f"the integration order leaves out {', '.join(missing)}",
                location="integration.order",
                related=missing,
            )

    if integration.strategy is IntegrationStrategy.MANUAL and not integration.notes:
        yield _issue(
            PlanIssueCode.INTEGRATION_MANUAL_WITHOUT_RATIONALE,
            PlanValidationSeverity.WARNING,
            "manual integration is declared without saying why",
            location="integration.notes",
            suggestion="Explain what makes automatic integration unsuitable here.",
        )

    notes = (integration.notes or "").lower()
    if any(claim in notes for claim in _AUTOMATIC_CONFLICT_CLAIMS):
        yield _issue(
            PlanIssueCode.INTEGRATION_CLAIMS_AUTOMATIC_CONFLICT_RESOLUTION,
            PlanValidationSeverity.WARNING,
            "the integration notes promise automatic conflict resolution, which FlowMarshal "
            "deliberately never does",
            location="integration.notes",
            suggestion="Conflicts always stop for review; say so instead.",
        )


# --------------------------------------------------------------------------- #
# Coherence
# --------------------------------------------------------------------------- #


def check_coherence(data: PlanValidationInput) -> Iterator[PlanValidationIssue]:
    """Whether the declared strategy matches the graph it describes."""
    revision = data.revision
    mode = revision.strategy.execution_mode
    graph = data.graph
    count = len(revision.assignments)

    if mode is PlanExecutionMode.SINGLE and count > 1:
        yield _issue(
            PlanIssueCode.STRATEGY_DISAGREES_WITH_GRAPH,
            PlanValidationSeverity.ERROR,
            f"execution_mode is SINGLE but the plan has {count} assignments",
            location="strategy.execution_mode",
            suggestion="Use SEQUENTIAL, PARALLEL or HYBRID.",
        )
    elif mode is PlanExecutionMode.PARALLEL and graph.is_acyclic and not graph.is_fully_parallel:
        yield _issue(
            PlanIssueCode.STRATEGY_DISAGREES_WITH_GRAPH,
            PlanValidationSeverity.WARNING,
            f"execution_mode is PARALLEL but the dependencies force {graph.depth} levels",
            location="strategy.execution_mode",
            suggestion="HYBRID describes a levelled graph honestly.",
        )
    elif (
        mode is PlanExecutionMode.SEQUENTIAL
        and graph.is_acyclic
        and count > 1
        and not graph.is_fully_sequential
    ):
        yield _issue(
            PlanIssueCode.STRATEGY_DISAGREES_WITH_GRAPH,
            PlanValidationSeverity.WARNING,
            "execution_mode is SEQUENTIAL but the dependencies allow assignments to run at "
            "the same time",
            location="strategy.execution_mode",
            suggestion="HYBRID or PARALLEL would use the available agents.",
        )

    per_agent: dict[str, list[str]] = {}
    for item in revision.assignments:
        per_agent.setdefault(item.agent, []).append(item.key)

    for agent, keys in sorted(per_agent.items()):
        if len(keys) > MAX_ASSIGNMENTS_PER_AGENT:
            yield _issue(
                PlanIssueCode.AGENT_OVERLOADED,
                PlanValidationSeverity.WARNING,
                f"agent {agent!r} holds {len(keys)} assignments ({', '.join(keys)})",
                location="assignments.*.agent",
                related=keys,
                suggestion="Spread the work, or merge the assignments into fewer.",
            )

    if len(per_agent) >= 3 and len(data.acceptance_ids) <= 1:
        yield _issue(
            PlanIssueCode.TOO_MANY_AGENTS_FOR_THE_WORK,
            PlanValidationSeverity.WARNING,
            f"{len(per_agent)} agents are used for a task with "
            f"{len(data.acceptance_ids)} acceptance criterion",
            location="assignments",
            suggestion="A small task rarely needs several implementers; consider review roles.",
        )

    implementers = [item for item in revision.assignments if _is_implementation(item)]
    scopes = _independent_owner_scopes(revision.assignments)
    if len(implementers) > 1 and scopes < len(implementers):
        yield _issue(
            PlanIssueCode.MORE_IMPLEMENTERS_THAN_INDEPENDENT_SCOPES,
            PlanValidationSeverity.WARNING,
            f"{len(implementers)} assignments implement changes but only {scopes} independent "
            f"scope(s) are claimed",
            location="assignments.*.path_claims",
            related=[item.key for item in implementers],
            suggestion="Split by scope, or give some agents review and test roles instead.",
        )


def _independent_owner_scopes(assignments: Sequence[PlannedAssignment]) -> int:
    """Count OWNER scopes that provably do not touch each other."""
    owned = [
        (item.key, claim)
        for item in assignments
        for claim in item.path_claims
        if claim.mode is PathClaimMode.OWNER
    ]
    if not owned:
        return 0

    groups: list[list[int]] = []
    for index, (_, claim) in enumerate(owned):
        for group in groups:
            if any(
                classify_overlap(claim.scope, owned[other][1].scope) is not OverlapKind.NONE
                for other in group
            ):
                group.append(index)
                break
        else:
            groups.append([index])
    return len(groups)


#: Order matters only for readability of the report.
DEFAULT_CHECKERS: tuple[Checker, ...] = (
    check_structure,
    check_dependencies,
    check_path_ownership,
    check_acceptance_coverage,
    check_verification,
    check_integration,
    check_coherence,
)


class PlanValidator:
    """Runs a set of checkers over a plan revision."""

    __slots__ = ("_checkers",)

    def __init__(self, checkers: Sequence[Checker] | None = None) -> None:
        self._checkers = tuple(checkers) if checkers is not None else DEFAULT_CHECKERS

    def validate(
        self,
        revision: PlanRevisionContent,
        *,
        task_id: str,
        acceptance_ids: Sequence[str] = (),
        verification: VerificationSuite | None = None,
        known_agents: Sequence[str] = (),
        graph: DependencyGraph | None = None,
    ) -> PlanValidationResult:
        """Validate a revision and return every issue found.

        Pure: the same inputs always produce the same report, which is what
        lets the result be recorded in an event and compared later.
        """
        data = PlanValidationInput(
            revision=revision,
            task_id=task_id,
            acceptance_ids=tuple(acceptance_ids),
            verification=verification,
            known_agents=tuple(known_agents),
            graph=graph if graph is not None else analyse_dependencies(revision.assignments),
        )

        issues: list[PlanValidationIssue] = []
        for checker in self._checkers:
            issues.extend(checker(data))
        return PlanValidationResult(issues=issues)
