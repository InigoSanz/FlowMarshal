"""Checkpoints: verifiable evidence of what an agent actually did.

A checkpoint deliberately combines two sources that can disagree:

* what the agent *says* it did (:class:`AgentCheckpointContribution`);
* what Git *shows* it did (:class:`GitEvidence`).

FlowMarshal never treats the first as authoritative. The next agent is told to
inspect the second.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from flowmarshal.domain.clock import UtcDatetime
from flowmarshal.domain.git import GitEvidence

__all__ = [
    "STAGED_PATCH_FILENAME",
    "WORKING_PATCH_FILENAME",
    "AgentCheckpointContribution",
    "Checkpoint",
    "CheckpointManifest",
    "VerificationEvidence",
    "VerificationOutcome",
]

CHECKPOINT_SCHEMA_VERSION = 1
WORKING_PATCH_FILENAME = "working.patch"
STAGED_PATCH_FILENAME = "staged.patch"


class VerificationOutcome(BaseModel):
    """Result of one verification command attached to a checkpoint."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    passed: bool
    exit_code: int | None = None
    duration_seconds: float = 0.0
    detail: str = ""


class VerificationEvidence(BaseModel):
    """Verification results known at checkpoint time.

    Empty in phase 2: nothing runs the suite yet. The shape is fixed now so the
    checkpoint format does not change when phase 7 starts filling it in.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    results: list[VerificationOutcome] = Field(default_factory=list)

    @property
    def ran(self) -> bool:
        """True when at least one verification was recorded."""
        return bool(self.results)

    @property
    def all_passed(self) -> bool:
        """True when verifications ran and every one passed."""
        return self.ran and all(item.passed for item in self.results)


class AgentCheckpointContribution(BaseModel):
    """What the agent reports about its own work.

    Treated as a claim, not as truth. It is stored next to the Git evidence
    precisely so the two can be compared.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    agent_id: str = Field(min_length=1)
    execution_id: str = Field(min_length=1)
    summary: str = ""
    completed: list[str] = Field(default_factory=list)
    pending: list[str] = Field(default_factory=list)
    failed_attempts: list[str] = Field(default_factory=list)
    notes: str | None = None


class CheckpointManifest(BaseModel):
    """``checkpoint.yaml``: everything needed to brief the next agent.

    The diffs live in sibling files rather than inside this document. A patch
    embedded in YAML is unreadable, re-quoted on every rewrite, and cannot be
    fed to ``git apply`` without extraction.

    Untracked file *contents* are not captured, only their paths. Phase 2
    therefore assumes a handoff continues in the same workspace; carrying
    untracked work across machines needs phase 3's worktrees.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = CHECKPOINT_SCHEMA_VERSION
    checkpoint_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    assignment_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    created_at: UtcDatetime

    workspace_id: str | None = None
    """Isolated workspace the evidence was captured from.

    ``None`` for phase 2 checkpoints, which were taken from the main checkout.
    """

    worktree_path: Path | None = None
    branch_name: str | None = None

    git: GitEvidence
    contribution: AgentCheckpointContribution
    verification: VerificationEvidence = VerificationEvidence()

    working_patch: str | None = None
    """Filename of the unstaged diff, ``None`` when the diff was empty."""

    staged_patch: str | None = None


@dataclass(frozen=True, slots=True)
class Checkpoint:
    """A manifest together with where it was written.

    The path is machine-local, which is why it is a runtime value and not part
    of the persisted manifest.
    """

    manifest: CheckpointManifest
    directory: Path

    @property
    def checkpoint_id(self) -> str:
        """Identifier of this checkpoint."""
        return self.manifest.checkpoint_id
