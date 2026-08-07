"""Plans: proposals for how to split a task, before anything is created.

A plan is **not** a set of assignments. Nothing is materialised until a specific
revision is approved: no branches, no worktrees, no processes, no assignments
(ADR-0011). Until then a plan is a document with an opinion.

Revisions are immutable. Editing a plan produces a new revision with its own
digest; the previous one stays on disk exactly as it was (ADR-0010).
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from flowmarshal.domain.clock import UtcDatetime
from flowmarshal.domain.path_claims import PathClaim

__all__ = [
    "MAX_ASSIGNMENTS",
    "PLAN_SCHEMA_VERSION",
    "ApprovedAssignmentMapping",
    "IntegrationPlan",
    "IntegrationStrategy",
    "PlanDocument",
    "PlanExecutionMode",
    "PlanRevisionContent",
    "PlanRevisionRef",
    "PlanRisk",
    "PlanStatus",
    "PlanStrategy",
    "PlannedAssignment",
    "RiskSeverity",
    "TaskPlan",
    "VerificationStrategy",
    "acceptance_criterion_id",
    "acceptance_criterion_ids",
]

PLAN_SCHEMA_VERSION = 1

#: A plan with more assignments than this is not a plan, it is a wish. The cap
#: also keeps the PLAN_APPROVED event inside the event-size limit.
MAX_ASSIGNMENTS = 24
MAX_CANDIDATE_AGENTS = 12
MAX_TEXT_LENGTH = 2000
MAX_LIST_ITEMS = 40

#: Assignment keys become part of error messages, branch-adjacent identifiers
#: and dependency references, so they stay boring on purpose.
_KEY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")

_ACCEPTANCE_PREFIX = "AC"


def acceptance_criterion_id(index: int) -> str:
    """Stable identifier for the acceptance criterion at ``index`` (0-based).

    Derived from position rather than stored: ``task.yaml`` keeps criteria as a
    plain list and phase 4 does not rewrite contracts written by earlier phases.
    """
    return f"{_ACCEPTANCE_PREFIX}-{index + 1:03d}"


def acceptance_criterion_ids(criteria: list[str]) -> tuple[str, ...]:
    """Identifiers for every criterion of a task, in order."""
    return tuple(acceptance_criterion_id(index) for index in range(len(criteria)))


class PlanStatus(StrEnum):
    """Where a plan stands."""

    PROPOSED = "PROPOSED"
    """Has revisions, none approved. Editable."""

    APPROVED = "APPROVED"
    """One revision was approved and its assignments materialised. Frozen."""

    REJECTED = "REJECTED"
    """Turned down. Frozen, but the artefacts are kept."""

    SUPERSEDED = "SUPERSEDED"
    """Replaced by another plan for the same task."""


#: Statuses after which a plan accepts no further revision.
FROZEN_PLAN_STATUSES: frozenset[PlanStatus] = frozenset(
    {PlanStatus.APPROVED, PlanStatus.REJECTED, PlanStatus.SUPERSEDED}
)


class PlanExecutionMode(StrEnum):
    """How the plan proposes to run its assignments."""

    SINGLE = "SINGLE"
    """One assignment does everything."""

    SEQUENTIAL = "SEQUENTIAL"
    """One after another, in a total order."""

    PARALLEL = "PARALLEL"
    """All at once; no assignment waits for another."""

    HYBRID = "HYBRID"
    """Levels: some parallel, some gated by dependencies."""


class IntegrationStrategy(StrEnum):
    """How the branches will eventually be combined. Phase 7 executes this."""

    MERGE = "MERGE"
    CHERRY_PICK = "CHERRY_PICK"
    MANUAL = "MANUAL"


class RiskSeverity(StrEnum):
    """How much a risk should worry the reader."""

    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class PlanStrategy(BaseModel):
    """The one-paragraph case for splitting the task this way."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    summary: str = Field(min_length=1, max_length=MAX_TEXT_LENGTH)
    execution_mode: PlanExecutionMode = PlanExecutionMode.SINGLE
    rationale: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)


class PlannedAssignment(BaseModel):
    """A proposed unit of work. Not an assignment until the plan is approved."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str = Field(min_length=1, max_length=40)
    """Stable, readable handle used by dependencies and the integration order.

    Deliberately not a list index: reordering a plan must not silently repoint
    a dependency. Translated to a real ``ASG-XXXXXXXX`` on approval.
    """

    agent: str = Field(min_length=1, max_length=40)
    role: str = Field(min_length=1, max_length=60)
    goal: str = Field(min_length=1, max_length=MAX_TEXT_LENGTH)

    deliverables: list[str] = Field(default_factory=list, max_length=MAX_LIST_ITEMS)
    depends_on: list[str] = Field(default_factory=list, max_length=MAX_LIST_ITEMS)
    path_claims: list[PathClaim] = Field(default_factory=list, max_length=MAX_LIST_ITEMS)
    acceptance_criteria: list[str] = Field(default_factory=list, max_length=MAX_LIST_ITEMS)
    notes: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)

    @model_validator(mode="after")
    def _validate_key_and_dependencies(self) -> Self:
        if not _KEY_PATTERN.match(self.key):
            msg = (
                f"assignment key {self.key!r} must match [a-z0-9][a-z0-9-]* and be at most "
                f"40 characters"
            )
            raise ValueError(msg)
        if self.key in self.depends_on:
            msg = f"assignment {self.key!r} depends on itself"
            raise ValueError(msg)
        if len(set(self.depends_on)) != len(self.depends_on):
            msg = f"assignment {self.key!r} lists a dependency twice"
            raise ValueError(msg)
        return self

    @property
    def owned_claims(self) -> tuple[PathClaim, ...]:
        """Claims this assignment takes primary responsibility for."""
        from flowmarshal.domain.path_claims import PathClaimMode

        return tuple(item for item in self.path_claims if item.mode is PathClaimMode.OWNER)


class IntegrationPlan(BaseModel):
    """How the resulting branches are meant to come back together.

    Declared now, executed in phase 7. Nothing here merges anything.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    strategy: IntegrationStrategy = IntegrationStrategy.MERGE
    order: list[str] = Field(default_factory=list, max_length=MAX_ASSIGNMENTS)
    notes: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)


class VerificationStrategy(BaseModel):
    """Which checks from ``.flowmarshal/verification.yaml`` prove the work."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    required_checks: list[str] = Field(default_factory=list, max_length=MAX_LIST_ITEMS)
    """Checks that must pass before the task as a whole is done."""

    assignment_checks: dict[str, list[str]] = Field(default_factory=dict)
    """Per-assignment checks, keyed by planned assignment key."""


class PlanRisk(BaseModel):
    """Something the plan expects might go wrong."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    severity: RiskSeverity = RiskSeverity.MEDIUM
    description: str = Field(min_length=1, max_length=MAX_TEXT_LENGTH)
    mitigation: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)


class PlanRevisionContent(BaseModel):
    """The full content of one revision. Serialised verbatim as its artefact.

    Immutable once written: the digest of the file is what an approval refers
    to, so changing it would silently change what was approved.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = PLAN_SCHEMA_VERSION
    plan_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    revision: int = Field(ge=1)
    coordinator_agent: str = Field(min_length=1)
    created_at: UtcDatetime

    candidate_agents: list[str] = Field(default_factory=list, max_length=MAX_CANDIDATE_AGENTS)
    strategy: PlanStrategy
    assignments: list[PlannedAssignment] = Field(min_length=1, max_length=MAX_ASSIGNMENTS)
    integration: IntegrationPlan = IntegrationPlan()
    verification: VerificationStrategy = VerificationStrategy()
    risks: list[PlanRisk] = Field(default_factory=list, max_length=MAX_LIST_ITEMS)
    assumptions: list[str] = Field(default_factory=list, max_length=MAX_LIST_ITEMS)

    @model_validator(mode="after")
    def _keys_are_unique(self) -> Self:
        keys = [item.key for item in self.assignments]
        duplicates = sorted({key for key in keys if keys.count(key) > 1})
        if duplicates:
            msg = f"assignment key(s) used more than once: {', '.join(duplicates)}"
            raise ValueError(msg)
        return self

    @property
    def keys(self) -> tuple[str, ...]:
        """Assignment keys, in declaration order."""
        return tuple(item.key for item in self.assignments)

    def assignment(self, key: str) -> PlannedAssignment | None:
        """The planned assignment with that key, or ``None``."""
        for candidate in self.assignments:
            if candidate.key == key:
                return candidate
        return None


class PlanDocument(BaseModel):
    """A plan as a human or an agent may write it, for import or revision.

    The generated fields (``plan_id``, ``revision``, ``created_at``) are
    *accepted and ignored* so that a document produced by ``plan show`` can be
    edited and fed straight back in. FlowMarshal always assigns them itself:
    trusting a plan id from a file would let one plan overwrite another.

    ``extra="forbid"`` still applies, so a genuine typo is rejected rather than
    quietly dropped.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = PLAN_SCHEMA_VERSION
    task_id: str = Field(min_length=1)

    plan_id: str | None = None
    revision: int | None = None
    created_at: UtcDatetime | None = None
    digest: str | None = None

    coordinator_agent: str | None = None
    candidate_agents: list[str] = Field(default_factory=list, max_length=MAX_CANDIDATE_AGENTS)
    strategy: PlanStrategy
    assignments: list[PlannedAssignment] = Field(min_length=1, max_length=MAX_ASSIGNMENTS)
    integration: IntegrationPlan = IntegrationPlan()
    verification: VerificationStrategy = VerificationStrategy()
    risks: list[PlanRisk] = Field(default_factory=list, max_length=MAX_LIST_ITEMS)
    assumptions: list[str] = Field(default_factory=list, max_length=MAX_LIST_ITEMS)

    @model_validator(mode="after")
    def _keys_are_unique(self) -> Self:
        keys = [item.key for item in self.assignments]
        duplicates = sorted({key for key in keys if keys.count(key) > 1})
        if duplicates:
            msg = f"assignment key(s) used more than once: {', '.join(duplicates)}"
            raise ValueError(msg)
        return self

    def into_revision(
        self,
        *,
        plan_id: str,
        revision: int,
        created_at: UtcDatetime,
        coordinator_agent: str,
        candidate_agents: list[str] | None = None,
    ) -> PlanRevisionContent:
        """Build the authoritative revision, replacing every generated field.

        ``coordinator_agent`` wins over the document's own value: FlowMarshal
        knows which agent it asked, and a document that claims otherwise is
        describing something that did not happen. An import has no real
        coordinator, so the caller passes the document's value there.
        """
        return PlanRevisionContent(
            plan_id=plan_id,
            task_id=self.task_id,
            revision=revision,
            created_at=created_at,
            coordinator_agent=coordinator_agent,
            candidate_agents=candidate_agents
            if candidate_agents is not None
            else list(self.candidate_agents),
            strategy=self.strategy,
            assignments=list(self.assignments),
            integration=self.integration,
            verification=self.verification,
            risks=list(self.risks),
            assumptions=list(self.assumptions),
        )


class PlanRevisionRef(BaseModel):
    """What the projection remembers about a revision.

    The full content stays in its artefact. Keeping a summary here means
    ``plan list`` does not have to open every file on disk.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    revision: int = Field(ge=1)
    digest: str = Field(min_length=1)
    artifact_path: str = Field(min_length=1)
    """Relative to the task directory, so the projection stays machine-portable."""

    created_at: UtcDatetime
    summary: str = ""
    assignment_count: int = Field(default=0, ge=0)
    error_count: int = Field(default=0, ge=0)
    warning_count: int = Field(default=0, ge=0)
    reason: str | None = None
    """Why this revision was made. ``None`` for the first."""

    @property
    def is_valid(self) -> bool:
        """True when validation found no errors at the time it was recorded."""
        return self.error_count == 0


class TaskPlan(BaseModel):
    """A plan and its revisions, as projected from the event log."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    status: PlanStatus = PlanStatus.PROPOSED
    coordinator_agent: str = Field(min_length=1)
    candidate_agents: list[str] = Field(default_factory=list)
    created_at: UtcDatetime
    updated_at: UtcDatetime

    revisions: list[PlanRevisionRef] = Field(default_factory=list)
    approved_revision: int | None = None
    rejected_revision: int | None = None
    rejection_reason: str | None = None

    @property
    def latest(self) -> PlanRevisionRef | None:
        """The most recent revision, which is the only one that may be approved."""
        return self.revisions[-1] if self.revisions else None

    @property
    def latest_revision_number(self) -> int:
        """Number of the most recent revision, or ``0`` when there is none."""
        latest = self.latest
        return latest.revision if latest else 0

    @property
    def is_frozen(self) -> bool:
        """True when the plan accepts no further revision."""
        return self.status in FROZEN_PLAN_STATUSES

    def revision(self, number: int) -> PlanRevisionRef | None:
        """The reference for a specific revision, or ``None``."""
        for candidate in self.revisions:
            if candidate.revision == number:
                return candidate
        return None


class ApprovedAssignmentMapping(BaseModel):
    """One planned assignment, resolved to the identifiers it will really use.

    Carried inside ``PLAN_APPROVED`` so the projector can materialise every
    assignment without reading a single file (ADR-0011).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str = Field(min_length=1)
    assignment_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    role: str = ""
    goal: str = ""
    depends_on: list[str] = Field(default_factory=list)
    """Real assignment ids, already translated from planned keys."""

    path_claims: list[PathClaim] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    verification_checks: list[str] = Field(default_factory=list)
