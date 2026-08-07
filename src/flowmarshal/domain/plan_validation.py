"""What a plan validator reports.

Every issue carries a machine-readable ``code``, a severity, where it was found,
which assignments it concerns and - whenever it can - what to do about it. A
validation report that only says "invalid plan" is a report nobody acts on.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "PlanIssueCode",
    "PlanValidationIssue",
    "PlanValidationResult",
    "PlanValidationSeverity",
]


class PlanValidationSeverity(StrEnum):
    """How much an issue should stop you."""

    ERROR = "ERROR"
    """Approval is refused. No flag overrides this."""

    WARNING = "WARNING"
    """Approval needs ``--accept-warnings``."""

    INFO = "INFO"
    """Worth knowing, blocks nothing."""


class PlanIssueCode(StrEnum):
    """Stable identifiers for every check the validator performs."""

    # -- structure ------------------------------------------------------- #
    UNSUPPORTED_SCHEMA = "UNSUPPORTED_SCHEMA"
    TASK_ID_MISMATCH = "TASK_ID_MISMATCH"
    DUPLICATE_ASSIGNMENT_KEY = "DUPLICATE_ASSIGNMENT_KEY"
    TOO_MANY_ASSIGNMENTS = "TOO_MANY_ASSIGNMENTS"
    AGENT_NOT_A_CANDIDATE = "AGENT_NOT_A_CANDIDATE"
    AGENT_NOT_REGISTERED = "AGENT_NOT_REGISTERED"
    EMPTY_GOAL = "EMPTY_GOAL"
    NO_DELIVERABLES = "NO_DELIVERABLES"

    # -- dependencies ---------------------------------------------------- #
    DEPENDENCY_NOT_FOUND = "DEPENDENCY_NOT_FOUND"
    DEPENDENCY_CYCLE = "DEPENDENCY_CYCLE"

    # -- path ownership -------------------------------------------------- #
    PATH_OWNER_CONFLICT = "PATH_OWNER_CONFLICT"
    PATH_OVERLAP_UNCERTAIN = "PATH_OVERLAP_UNCERTAIN"
    PATH_SHARED_SCOPE = "PATH_SHARED_SCOPE"
    PATH_WRITE_OVER_READ_ONLY = "PATH_WRITE_OVER_READ_ONLY"
    NO_PATH_CLAIMS = "NO_PATH_CLAIMS"

    # -- acceptance coverage --------------------------------------------- #
    ACCEPTANCE_NOT_COVERED = "ACCEPTANCE_NOT_COVERED"
    ACCEPTANCE_UNKNOWN = "ACCEPTANCE_UNKNOWN"
    ACCEPTANCE_OVER_COVERED = "ACCEPTANCE_OVER_COVERED"
    ACCEPTANCE_DOCUMENTATION_ONLY = "ACCEPTANCE_DOCUMENTATION_ONLY"
    NO_ACCEPTANCE_CRITERIA = "NO_ACCEPTANCE_CRITERIA"

    # -- verification ---------------------------------------------------- #
    VERIFICATION_SUITE_MISSING = "VERIFICATION_SUITE_MISSING"
    VERIFICATION_CHECK_NOT_FOUND = "VERIFICATION_CHECK_NOT_FOUND"
    VERIFICATION_NO_FINAL_CHECK = "VERIFICATION_NO_FINAL_CHECK"
    VERIFICATION_ASSIGNMENT_UNCHECKED = "VERIFICATION_ASSIGNMENT_UNCHECKED"
    VERIFICATION_CHECK_FOR_UNKNOWN_ASSIGNMENT = "VERIFICATION_CHECK_FOR_UNKNOWN_ASSIGNMENT"

    # -- integration ----------------------------------------------------- #
    INTEGRATION_UNKNOWN_ASSIGNMENT = "INTEGRATION_UNKNOWN_ASSIGNMENT"
    INTEGRATION_DUPLICATE_ENTRY = "INTEGRATION_DUPLICATE_ENTRY"
    INTEGRATION_ORDER_VIOLATES_DEPENDENCIES = "INTEGRATION_ORDER_VIOLATES_DEPENDENCIES"
    INTEGRATION_ORDER_INCOMPLETE = "INTEGRATION_ORDER_INCOMPLETE"
    INTEGRATION_MANUAL_WITHOUT_RATIONALE = "INTEGRATION_MANUAL_WITHOUT_RATIONALE"
    INTEGRATION_CLAIMS_AUTOMATIC_CONFLICT_RESOLUTION = (
        "INTEGRATION_CLAIMS_AUTOMATIC_CONFLICT_RESOLUTION"
    )

    # -- coherence ------------------------------------------------------- #
    STRATEGY_DISAGREES_WITH_GRAPH = "STRATEGY_DISAGREES_WITH_GRAPH"
    TOO_MANY_AGENTS_FOR_THE_WORK = "TOO_MANY_AGENTS_FOR_THE_WORK"
    AGENT_OVERLOADED = "AGENT_OVERLOADED"
    MORE_IMPLEMENTERS_THAN_INDEPENDENT_SCOPES = "MORE_IMPLEMENTERS_THAN_INDEPENDENT_SCOPES"


class PlanValidationIssue(BaseModel):
    """One finding about a plan revision."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: PlanIssueCode
    severity: PlanValidationSeverity
    message: str = Field(min_length=1)

    location: str = ""
    """Dotted path into the revision, e.g. ``assignments.backend.path_claims[0]``."""

    related_assignments: list[str] = Field(default_factory=list)
    suggestion: str | None = None


class PlanValidationResult(BaseModel):
    """Everything the validator found, in the order it found it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    issues: list[PlanValidationIssue] = Field(default_factory=list)

    @property
    def errors(self) -> tuple[PlanValidationIssue, ...]:
        """Issues that block approval outright."""
        return tuple(item for item in self.issues if item.severity is PlanValidationSeverity.ERROR)

    @property
    def warnings(self) -> tuple[PlanValidationIssue, ...]:
        """Issues that need ``--accept-warnings``."""
        return tuple(
            item for item in self.issues if item.severity is PlanValidationSeverity.WARNING
        )

    @property
    def infos(self) -> tuple[PlanValidationIssue, ...]:
        """Issues that block nothing."""
        return tuple(item for item in self.issues if item.severity is PlanValidationSeverity.INFO)

    @property
    def has_errors(self) -> bool:
        """True when the plan cannot be approved."""
        return bool(self.errors)

    @property
    def is_clean(self) -> bool:
        """True when nothing at all was found."""
        return not self.issues

    def merged_with(self, other: PlanValidationResult) -> PlanValidationResult:
        """Combine two reports, keeping order."""
        return PlanValidationResult(issues=[*self.issues, *other.issues])
