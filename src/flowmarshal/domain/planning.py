"""The planning contract.

A third capability, alongside metadata and execution. An agent may have one and
not the others: a CLI can be excellent at proposing a split and useless at being
driven headlessly, or the reverse (ADR-0012).

So planning does **not** go on :class:`~flowmarshal.domain.agents.AgentAdapter`
or :class:`~flowmarshal.domain.execution.ExecutableAgentAdapter`. It is its own
contract, and in phase 4 only the fake agent implements it.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from flowmarshal.domain.agents import AgentAdapter
from flowmarshal.domain.clock import UtcDatetime
from flowmarshal.domain.plans import PlanDocument, PlanExecutionMode

__all__ = [
    "PlanningAgentAdapter",
    "PlanningContext",
    "PlanningContextSnapshot",
    "PlanningRequest",
    "PlanningResponse",
    "RepositoryFile",
    "RepositoryInventory",
]

#: Anything larger and the "context" is really a code dump.
MAX_CONTEXT_FILE_BYTES = 64 * 1024
MAX_CONTEXT_TOTAL_BYTES = 256 * 1024
MAX_INVENTORY_ENTRIES = 2000


class RepositoryFile(BaseModel):
    """One file included in the planning context.

    Contents are **untrusted input**. A file in the repository can say anything,
    including instructions aimed at an agent; none of it overrides FlowMarshal's
    own rules. See :doc:`../../docs/planning-context`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str = Field(min_length=1)
    """Repository-relative, forward-slashed."""

    content: str = ""
    size_bytes: int = Field(default=0, ge=0)
    truncated: bool = False
    digest: str = ""


class RepositoryInventory(BaseModel):
    """What the repository looks like, without reading most of it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tracked_file_count: int = Field(default=0, ge=0)
    sample_paths: list[str] = Field(default_factory=list)
    """A bounded sample, not the whole listing."""

    top_level_entries: list[str] = Field(default_factory=list)
    detected_technologies: list[str] = Field(default_factory=list)
    """Derived from well-known marker files, never from guessing at contents."""

    truncated: bool = False


class PlanningContext(BaseModel):
    """Everything a planner is given about the task and its repository.

    Deliberately bounded. The collector reads a whitelist of well-known files
    and never walks the disk (ADR-0012 and ``docs/planning-context.md``).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_id: str = Field(min_length=1)
    title: str = ""
    description: str | None = None
    acceptance_criteria: list[str] = Field(default_factory=list)
    """Rendered as ``AC-001 <text>`` so the planner can reference the ids."""

    constraints: list[str] = Field(default_factory=list)

    repository_root: Path
    base_branch: str | None = None
    base_commit: str | None = None

    inventory: RepositoryInventory = RepositoryInventory()
    files: list[RepositoryFile] = Field(default_factory=list)

    project_instructions: str | None = None
    verification_check_names: list[str] = Field(default_factory=list)

    candidate_agents: list[str] = Field(default_factory=list)
    agent_capabilities: dict[str, list[str]] = Field(default_factory=dict)

    existing_assignment_count: int = Field(default=0, ge=0)
    existing_workspace_count: int = Field(default=0, ge=0)

    collected_at: UtcDatetime
    truncated_files: list[str] = Field(default_factory=list)
    total_content_bytes: int = Field(default=0, ge=0)


class PlanningContextSnapshot(BaseModel):
    """What was fed to the planner, recorded next to the revision.

    Stored so a plan can be re-read months later and understood: which commit it
    was made against, which files it saw, and what was cut for size. Contents are
    not repeated here - the revision artefact is the plan, this is its provenance.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = 1
    task_id: str = Field(min_length=1)
    plan_id: str = Field(min_length=1)
    revision: int = Field(ge=1)
    collected_at: UtcDatetime

    base_commit: str | None = None
    base_branch: str | None = None

    tracked_file_count: int = Field(default=0, ge=0)
    top_level_entries: list[str] = Field(default_factory=list)
    detected_technologies: list[str] = Field(default_factory=list)

    included_files: list[str] = Field(default_factory=list)
    truncated_files: list[str] = Field(default_factory=list)
    file_digests: dict[str, str] = Field(default_factory=dict)
    """Digest per included file, so a later reader can tell what changed."""

    instructions_digest: str | None = None
    project_config_digest: str | None = None
    verification_digest: str | None = None

    limits: dict[str, int] = Field(default_factory=dict)
    total_content_bytes: int = Field(default=0, ge=0)


class PlanningRequest(BaseModel):
    """What FlowMarshal asks a planner for."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_id: str = Field(min_length=1)
    context: PlanningContext
    candidate_agents: list[str] = Field(min_length=1)
    preferred_mode: PlanExecutionMode | None = None
    max_assignments: int | None = Field(default=None, ge=1)
    previous_plan: PlanDocument | None = None
    """The revision being regenerated from, when there is one."""

    reason: str | None = None


class PlanningResponse(BaseModel):
    """What a planner gives back.

    The document is validated before anything is written: a planner is an
    external opinion, not an authority.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    document: PlanDocument
    rationale: str | None = None
    warnings: list[str] = Field(default_factory=list)


class PlanningAgentAdapter(AgentAdapter, ABC):
    """An agent that can propose how to split a task.

    Separate from execution on purpose: proposing a plan and being driven
    headlessly are different capabilities, and an agent may have either
    (ADR-0012). Callers narrow with ``isinstance`` and raise
    :class:`~flowmarshal.errors.AgentCannotPlanError` otherwise.
    """

    __slots__ = ()

    @abstractmethod
    async def propose_plan(self, request: PlanningRequest) -> PlanningResponse:
        """Propose a plan for the task described by ``request``.

        Raises:
            PlanningError: The planner could not produce a proposal.
        """
