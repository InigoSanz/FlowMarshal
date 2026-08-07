"""Use cases: approving and rejecting a plan.

Approval is the moment a document becomes work. Everything before it is
reversible by deleting a file; everything after it has assignments attached, so
the checks here are deliberately strict.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from flowmarshal.application.dependencies import TaskServices
from flowmarshal.application.plan_revisions import PlanRevisionWriter
from flowmarshal.domain.assignments import Assignment
from flowmarshal.domain.events import PlanApprovedPayload, PlanRejectedPayload
from flowmarshal.domain.plan_validation import PlanValidationResult
from flowmarshal.domain.plans import ApprovedAssignmentMapping, PlanRevisionContent, TaskPlan
from flowmarshal.domain.tasks import TaskState
from flowmarshal.errors import (
    PlanFrozenError,
    PlanNotApprovableError,
    PlanNotFoundError,
    PlanRevisionNotFoundError,
    StalePlanRevisionError,
)
from flowmarshal.planning.dag import DependencyGraph, analyse_dependencies
from flowmarshal.storage.plan_repository import PlanRepository

__all__ = ["ApprovalPreview", "ApprovePlanService", "ApprovedPlan", "RejectPlanService"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ApprovalPreview:
    """What the user is shown before committing to an approval."""

    plan: TaskPlan
    revision: PlanRevisionContent
    digest: str
    validation: PlanValidationResult
    graph: DependencyGraph

    @property
    def assignment_count(self) -> int:
        """How many assignments would be created."""
        return len(self.revision.assignments)

    @property
    def agents(self) -> tuple[str, ...]:
        """Distinct agents the plan would put to work."""
        return tuple(dict.fromkeys(item.agent for item in self.revision.assignments))


@dataclass(frozen=True, slots=True)
class ApprovedPlan:
    """The outcome of approving a revision."""

    plan: TaskPlan
    revision: PlanRevisionContent
    assignments: tuple[Assignment, ...]
    state: TaskState
    graph: DependencyGraph
    accepted_warnings: int


class ApprovePlanService:
    """Turns an approved revision into ``PENDING`` assignments.

    The approval names a revision on purpose, and that revision must still be
    the latest. Approving by plan id alone would let a revision that arrived
    since you last looked be approved without anyone reading it.
    """

    __slots__ = ("_plans", "_services", "_writer")

    def __init__(
        self,
        services: TaskServices,
        plans: PlanRepository,
        *,
        writer: PlanRevisionWriter | None = None,
    ) -> None:
        self._services = services
        self._plans = plans
        self._writer = writer or PlanRevisionWriter(services, plans)

    async def preview(self, task_id: str, plan_id: str, revision: int) -> ApprovalPreview:
        """Load and re-check a revision without changing anything.

        Raises:
            PlanNotFoundError: The plan does not belong to the task.
            PlanRevisionNotFoundError: No such revision.
            StalePlanRevisionError: A newer revision exists.
            PlanDigestMismatchError: The artefact was edited on disk.
        """
        spec = await self._services.repository.load_spec(task_id)
        state = await self._services.project(task_id)
        plan = self._require_plan(state, task_id, plan_id)

        reference = plan.revision(revision)
        if reference is None:
            raise PlanRevisionNotFoundError(plan_id, revision, plan.latest_revision_number)
        if revision != plan.latest_revision_number:
            raise StalePlanRevisionError(plan_id, revision, plan.latest_revision_number)

        # Digest verified on read: an artefact edited since it was recorded is
        # not the thing the user is about to approve.
        content = await self._plans.read_revision(
            task_id, plan_id, revision, expected_digest=reference.digest
        )
        validation = await self._writer.validate(spec, content)

        return ApprovalPreview(
            plan=plan,
            revision=content,
            digest=reference.digest,
            validation=validation,
            graph=analyse_dependencies(content.assignments),
        )

    async def execute(
        self,
        task_id: str,
        plan_id: str,
        revision: int,
        *,
        accept_warnings: bool = False,
    ) -> ApprovedPlan:
        """Approve a revision and materialise every assignment it proposed.

        All of them, through a single ``PLAN_APPROVED`` event. There is no
        observable state in which half a plan exists (ADR-0011).

        Raises:
            PlanFrozenError: The plan was already approved or rejected.
            StalePlanRevisionError: The revision is no longer the latest.
            PlanNotApprovableError: Validation found errors, or warnings that
                were not accepted.
        """
        services = self._services
        preview = await self.preview(task_id, plan_id, revision)

        if preview.plan.is_frozen:
            raise PlanFrozenError(plan_id, preview.plan.status.value)

        if preview.validation.has_errors:
            codes = ", ".join(sorted({item.code.value for item in preview.validation.errors}))
            raise PlanNotApprovableError(
                plan_id,
                revision,
                f"validation found {len(preview.validation.errors)} error(s) [{codes}]. "
                f"Errors are never overridable; revise the plan.",
            )

        warnings = preview.validation.warnings
        if warnings and not accept_warnings:
            codes = ", ".join(sorted({item.code.value for item in warnings}))
            raise PlanNotApprovableError(
                plan_id,
                revision,
                f"validation found {len(warnings)} warning(s) [{codes}]. "
                f"Review them and pass --accept-warnings to proceed.",
            )

        mappings = self._build_mappings(preview.revision)
        by_key = {item.key: item.assignment_id for item in mappings}

        await services.events.append(
            task_id,
            services.event_factory.plan_approved(
                task_id,
                PlanApprovedPayload(
                    plan_id=plan_id,
                    revision=revision,
                    digest=preview.digest,
                    coordinator_agent=preview.revision.coordinator_agent,
                    strategy_summary=preview.revision.strategy.summary,
                    execution_mode=preview.revision.strategy.execution_mode,
                    assignments=mappings,
                    integration_strategy=preview.revision.integration.strategy,
                    integration_order=[
                        by_key[key] for key in preview.revision.integration.order if key in by_key
                    ],
                    required_checks=list(preview.revision.verification.required_checks),
                    accepted_warnings=len(warnings),
                ),
            ),
        )

        state = await services.refresh_state(task_id)
        plan = state.plan(plan_id)
        if plan is not None:
            await self._plans.write_summary(plan)

        created = tuple(
            assignment
            for mapping in mappings
            if (assignment := state.assignment(mapping.assignment_id)) is not None
        )
        logger.debug(
            "Approved revision %s of plan %s, materialising %s assignment(s)",
            revision,
            plan_id,
            len(created),
        )
        return ApprovedPlan(
            plan=plan or preview.plan,
            revision=preview.revision,
            assignments=created,
            state=state,
            graph=preview.graph,
            accepted_warnings=len(warnings),
        )

    def _build_mappings(self, revision: PlanRevisionContent) -> list[ApprovedAssignmentMapping]:
        """Allocate real ids and translate every dependency to one.

        Done here rather than in the projector so the event carries resolved
        identifiers: a projection must never have to invent an id, or replaying
        the log twice would produce two different histories.
        """
        checks = revision.verification.assignment_checks
        identifiers = {
            item.key: self._services.ids.new_assignment_id() for item in revision.assignments
        }
        return [
            ApprovedAssignmentMapping(
                key=item.key,
                assignment_id=identifiers[item.key],
                agent_id=item.agent,
                role=item.role,
                goal=item.goal,
                depends_on=[identifiers[key] for key in item.depends_on if key in identifiers],
                path_claims=list(item.path_claims),
                acceptance_criteria=list(item.acceptance_criteria),
                verification_checks=list(checks.get(item.key, [])),
            )
            for item in revision.assignments
        ]

    @staticmethod
    def _require_plan(state: TaskState, task_id: str, plan_id: str) -> TaskPlan:
        plan = state.plan(plan_id)
        if plan is None:
            raise PlanNotFoundError(plan_id, task_id, tuple(item.plan_id for item in state.plans))
        return plan


class RejectPlanService:
    """Turns a plan down. Artefacts are kept; nothing is deleted."""

    __slots__ = ("_plans", "_services")

    def __init__(self, services: TaskServices, plans: PlanRepository) -> None:
        self._services = services
        self._plans = plans

    async def execute(self, task_id: str, plan_id: str, *, reason: str) -> TaskPlan:
        """Reject a plan, recording which revision was on screen at the time.

        Raises:
            PlanNotFoundError: The plan does not belong to the task.
            PlanFrozenError: It was already approved or rejected.
        """
        services = self._services
        await services.repository.load_spec(task_id)
        state = await services.project(task_id)

        plan = state.plan(plan_id)
        if plan is None:
            raise PlanNotFoundError(plan_id, task_id, tuple(item.plan_id for item in state.plans))
        if plan.is_frozen:
            raise PlanFrozenError(plan_id, plan.status.value)

        await services.events.append(
            task_id,
            services.event_factory.plan_rejected(
                task_id,
                PlanRejectedPayload(
                    plan_id=plan_id,
                    revision=plan.latest_revision_number,
                    reason=reason,
                ),
            ),
        )

        refreshed = await services.refresh_state(task_id)
        rejected = refreshed.plan(plan_id)
        if rejected is not None:
            await self._plans.write_summary(rejected)
        return rejected or plan
