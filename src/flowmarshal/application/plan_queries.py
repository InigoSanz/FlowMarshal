"""Read-only use cases for plans and materialised assignments."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from flowmarshal.application.dependencies import TaskServices
from flowmarshal.application.plan_revisions import PlanRevisionWriter
from flowmarshal.domain.assignments import Assignment
from flowmarshal.domain.plan_validation import PlanValidationResult
from flowmarshal.domain.planning import PlanningContextSnapshot
from flowmarshal.domain.plans import (
    PlanRevisionContent,
    PlanRevisionRef,
    TaskPlan,
    acceptance_criterion_id,
)
from flowmarshal.domain.readiness import ReadinessReport, evaluate_readiness
from flowmarshal.domain.tasks import TaskSpec, TaskState
from flowmarshal.domain.workspaces import Workspace
from flowmarshal.errors import (
    FlowMarshalError,
    PlanNotFoundError,
    PlanRevisionNotFoundError,
)
from flowmarshal.planning.dag import DependencyGraph, analyse_dependencies
from flowmarshal.storage.plan_repository import PlanRepository

__all__ = [
    "AssignmentView",
    "ListAssignmentsService",
    "ListPlansService",
    "PlanSummary",
    "PlanView",
    "ShowPlanService",
    "ValidatePlanService",
]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PlanSummary:
    """One row of ``flowmarshal plan list``."""

    plan: TaskPlan
    latest: PlanRevisionRef | None

    @property
    def error_count(self) -> int:
        """Errors recorded for the latest revision."""
        return self.latest.error_count if self.latest else 0

    @property
    def warning_count(self) -> int:
        """Warnings recorded for the latest revision."""
        return self.latest.warning_count if self.latest else 0


@dataclass(frozen=True, slots=True)
class PlanView:
    """Everything ``flowmarshal plan show`` renders."""

    plan: TaskPlan
    reference: PlanRevisionRef
    revision: PlanRevisionContent
    validation: PlanValidationResult
    graph: DependencyGraph
    context: PlanningContextSnapshot | None
    acceptance_criteria: tuple[tuple[str, str], ...]
    """``(AC-001, text)`` pairs, so the plan's references can be read."""


@dataclass(frozen=True, slots=True)
class AssignmentView:
    """One row of ``flowmarshal task assignments``."""

    assignment: Assignment
    readiness: ReadinessReport
    workspace: Workspace | None


class ListPlansService:
    """Summarises the plans of a task."""

    __slots__ = ("_services",)

    def __init__(self, services: TaskServices) -> None:
        self._services = services

    async def execute(self, task_id: str) -> tuple[PlanSummary, ...]:
        """Return one summary per plan, oldest first.

        Raises:
            TaskNotFoundError: The task does not exist.
        """
        await self._services.repository.load_spec(task_id)
        state = await self._services.project(task_id)
        return tuple(PlanSummary(plan=item, latest=item.latest) for item in state.plans)


class ShowPlanService:
    """Loads one revision with its validation, graph and context."""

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

    async def execute(self, task_id: str, plan_id: str, *, revision: int | None = None) -> PlanView:
        """Load a revision, defaulting to the latest.

        The digest is verified on read, so an artefact edited on disk is
        reported rather than displayed as if it were the recorded plan.

        Raises:
            PlanNotFoundError: The plan does not belong to the task.
            PlanRevisionNotFoundError: No such revision.
            PlanDigestMismatchError: The artefact was edited.
        """
        spec = await self._services.repository.load_spec(task_id)
        state = await self._services.project(task_id)
        plan = _require_plan(state, task_id, plan_id)

        number = revision if revision is not None else plan.latest_revision_number
        reference = plan.revision(number)
        if reference is None:
            raise PlanRevisionNotFoundError(plan_id, number, plan.latest_revision_number)

        content = await self._plans.read_revision(
            task_id, plan_id, number, expected_digest=reference.digest
        )
        validation = await self._writer.validate(spec, content)

        return PlanView(
            plan=plan,
            reference=reference,
            revision=content,
            validation=validation,
            graph=analyse_dependencies(content.assignments),
            context=await self._safe_context(task_id, plan_id, number),
            acceptance_criteria=_criteria(spec),
        )

    async def _safe_context(
        self, task_id: str, plan_id: str, revision: int
    ) -> PlanningContextSnapshot | None:
        try:
            return await self._plans.read_context(task_id, plan_id, revision)
        except FlowMarshalError:
            logger.warning(
                "Context snapshot for %s revision %s is unreadable",
                plan_id,
                revision,
                exc_info=True,
            )
            return None


class ValidatePlanService:
    """Re-validates a stored revision without changing anything."""

    __slots__ = ("_show",)

    def __init__(
        self,
        services: TaskServices,
        plans: PlanRepository,
        *,
        writer: PlanRevisionWriter | None = None,
    ) -> None:
        self._show = ShowPlanService(services, plans, writer=writer)

    async def execute(self, task_id: str, plan_id: str, *, revision: int | None = None) -> PlanView:
        """Validate a revision as it stands on disk right now."""
        return await self._show.execute(task_id, plan_id, revision=revision)


class ListAssignmentsService:
    """Shows every assignment with its derived readiness."""

    __slots__ = ("_services",)

    def __init__(self, services: TaskServices) -> None:
        self._services = services

    async def execute(self, task_id: str) -> tuple[AssignmentView, ...]:
        """Return one view per assignment, in creation order.

        Readiness is computed here rather than stored: it is a question about
        the current state of the dependencies, and a cached answer would drift.

        Raises:
            TaskNotFoundError: The task does not exist.
        """
        await self._services.repository.load_spec(task_id)
        state = await self._services.project(task_id)
        lookup = {item.assignment_id: item for item in state.assignments}

        return tuple(
            AssignmentView(
                assignment=item,
                readiness=evaluate_readiness(item, lookup),
                workspace=state.workspace(item.workspace_id) if item.workspace_id else None,
            )
            for item in state.assignments
        )


def _require_plan(state: TaskState, task_id: str, plan_id: str) -> TaskPlan:
    plan = state.plan(plan_id)
    if plan is None:
        raise PlanNotFoundError(plan_id, task_id, tuple(item.plan_id for item in state.plans))
    return plan


def _criteria(spec: TaskSpec) -> tuple[tuple[str, str], ...]:
    return tuple(
        (acceptance_criterion_id(index), text)
        for index, text in enumerate(spec.acceptance_criteria)
    )
