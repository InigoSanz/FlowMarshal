"""Writing plan revisions, with compensation.

Every path that produces a revision - generating, importing, revising,
regenerating - goes through here, so the ordering and the rollback are
implemented once.

The artefact is written **before** the event, because the event references its
digest. If the append then fails, the file is removed again: a revision nobody
recorded must not linger and look real. If the removal also fails, that is
reported rather than swallowed (ADR-0010).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from flowmarshal.application.dependencies import TaskServices
from flowmarshal.application.planning_context import PlanningContextCollector
from flowmarshal.application.project_files import load_verification_suite
from flowmarshal.domain.events import EventBuilder, PlanProposedPayload, PlanRevisedPayload
from flowmarshal.domain.plan_validation import PlanValidationResult
from flowmarshal.domain.planning import PlanningContext
from flowmarshal.domain.plans import (
    PlanDocument,
    PlanRevisionContent,
    TaskPlan,
    acceptance_criterion_ids,
)
from flowmarshal.domain.tasks import TaskSpec, TaskState
from flowmarshal.errors import (
    FlowMarshalError,
    PlanCompensationError,
    PlanFrozenError,
    PlanNotFoundError,
)
from flowmarshal.planning.dag import analyse_dependencies
from flowmarshal.planning.validator import PlanValidator
from flowmarshal.storage.plan_repository import PlanRepository, StoredRevision

__all__ = ["PlanRevisionWriter", "RecordedRevision"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RecordedRevision:
    """A revision that is now both on disk and in the history."""

    plan: TaskPlan
    revision: PlanRevisionContent
    stored: StoredRevision
    validation: PlanValidationResult
    state: TaskState

    @property
    def plan_id(self) -> str:
        """Identifier of the plan this revision belongs to."""
        return self.revision.plan_id


class PlanRevisionWriter:
    """Validates, persists and records a plan revision."""

    __slots__ = ("_plans", "_services", "_validator")

    def __init__(
        self,
        services: TaskServices,
        plans: PlanRepository,
        *,
        validator: PlanValidator | None = None,
    ) -> None:
        self._services = services
        self._plans = plans
        self._validator = validator or PlanValidator()

    async def propose(
        self,
        spec: TaskSpec,
        document: PlanDocument,
        *,
        coordinator_agent: str,
        candidate_agents: list[str],
        source: str,
        context: PlanningContext | None = None,
    ) -> RecordedRevision:
        """Record the first revision of a new plan.

        Raises:
            PlanArtifactError: The artefact could not be written.
            PlanCompensationError: It was written but could not be recorded or
                removed again.
        """
        services = self._services
        plan_id = services.ids.new_plan_id()
        revision = document.into_revision(
            plan_id=plan_id,
            revision=1,
            created_at=services.clock.now(),
            coordinator_agent=coordinator_agent,
            candidate_agents=candidate_agents,
        )
        validation = await self.validate(spec, revision)
        stored = await self._write(revision, context)

        payload = PlanProposedPayload(
            plan_id=plan_id,
            revision=1,
            coordinator_agent=revision.coordinator_agent,
            candidate_agents=list(revision.candidate_agents),
            digest=stored.digest,
            artifact_path=stored.relative_path,
            summary=revision.strategy.summary,
            assignment_count=len(revision.assignments),
            error_count=len(validation.errors),
            warning_count=len(validation.warnings),
            source=source,
        )
        await self._record(
            spec.id,
            revision,
            services.event_factory.plan_proposed(spec.id, payload),
            stored,
        )
        return await self._finish(spec.id, revision, stored, validation)

    async def revise(
        self,
        spec: TaskSpec,
        state: TaskState,
        plan_id: str,
        document: PlanDocument,
        *,
        reason: str,
        source: str,
        context: PlanningContext | None = None,
    ) -> RecordedRevision:
        """Add a revision to an existing plan.

        Raises:
            PlanNotFoundError: The plan does not belong to the task.
            PlanFrozenError: The plan was approved or rejected.
        """
        plan = state.plan(plan_id)
        if plan is None:
            raise PlanNotFoundError(plan_id, spec.id, tuple(item.plan_id for item in state.plans))
        if plan.is_frozen:
            raise PlanFrozenError(plan_id, plan.status.value)

        services = self._services
        previous = plan.latest_revision_number
        number = previous + 1

        revision = document.into_revision(
            plan_id=plan_id,
            revision=number,
            created_at=services.clock.now(),
            coordinator_agent=plan.coordinator_agent,
            candidate_agents=list(plan.candidate_agents),
        )
        validation = await self.validate(spec, revision)
        stored = await self._write(revision, context)

        payload = PlanRevisedPayload(
            plan_id=plan_id,
            previous_revision=previous,
            revision=number,
            digest=stored.digest,
            artifact_path=stored.relative_path,
            summary=revision.strategy.summary,
            assignment_count=len(revision.assignments),
            error_count=len(validation.errors),
            warning_count=len(validation.warnings),
            reason=reason,
            source=source,
        )
        await self._record(
            spec.id, revision, services.event_factory.plan_revised(spec.id, payload), stored
        )
        return await self._finish(spec.id, revision, stored, validation)

    async def validate(self, spec: TaskSpec, revision: PlanRevisionContent) -> PlanValidationResult:
        """Run the validator with everything it needs from the project."""
        suite = await load_verification_suite(spec.repository.root)
        return self._validator.validate(
            revision,
            task_id=spec.id,
            acceptance_ids=acceptance_criterion_ids(spec.acceptance_criteria),
            verification=suite,
            known_agents=self._services.registry.ids,
            graph=analyse_dependencies(revision.assignments),
        )

    # ------------------------------------------------------------------ #

    async def _write(
        self, revision: PlanRevisionContent, context: PlanningContext | None
    ) -> StoredRevision:
        snapshot = None
        if context is not None:
            collector = PlanningContextCollector(self._services.git, self._services.clock)
            snapshot = await collector.snapshot(
                context, plan_id=revision.plan_id, revision=revision.revision
            )
        return await self._plans.write_revision(revision, context=snapshot)

    async def _record(
        self,
        task_id: str,
        revision: PlanRevisionContent,
        builder: EventBuilder,
        stored: StoredRevision,
    ) -> None:
        """Append the event, removing the artefact again if that fails.

        Only ever removes the file this operation just created. Earlier
        revisions are immutable and are never touched by a rollback.
        """
        try:
            await self._services.events.append(task_id, builder)
        except Exception as cause:
            logger.warning("Rolling back unrecorded plan revision %s", stored.path, exc_info=True)
            try:
                await self._plans.discard_revision(task_id, revision.plan_id, revision.revision)
            except (OSError, FlowMarshalError) as cleanup:
                raise PlanCompensationError(stored.path, str(cause), str(cleanup)) from cause
            raise

    async def _finish(
        self,
        task_id: str,
        revision: PlanRevisionContent,
        stored: StoredRevision,
        validation: PlanValidationResult,
    ) -> RecordedRevision:
        """Refresh the projection and the readable summary.

        A failure here loses nothing: the event is already recorded and
        ``task rebuild-state`` regenerates the projection.
        """
        state = await self._services.refresh_state(task_id)
        plan = state.plan(revision.plan_id)
        if plan is None:  # pragma: no cover - the projector just created it
            raise PlanNotFoundError(revision.plan_id, task_id, ())

        await self._plans.write_summary(plan)
        return RecordedRevision(
            plan=plan,
            revision=revision,
            stored=stored,
            validation=validation,
            state=state,
        )
