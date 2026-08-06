"""Agent execution contracts.

Phase 1 gave every agent metadata and a diagnostic probe. Phase 2 adds a second,
narrower contract for agents that can actually be *run*, and only the fake agent
implements it (ADR-0007). The real CLIs keep their phase 1 surface: an adapter
that advertises ``start()`` and then raises would be worse than one that never
advertised it.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from flowmarshal.domain.agents import AgentAdapter
from flowmarshal.domain.assignments import Assignment
from flowmarshal.domain.checkpoints import (
    AgentCheckpointContribution,
    Checkpoint,
    CheckpointManifest,
)
from flowmarshal.domain.clock import UtcDatetime

__all__ = [
    "AgentExecution",
    "AgentExecutionRequest",
    "AgentExecutionStatus",
    "ExecutableAgentAdapter",
    "HandoffResult",
]


class AgentExecutionStatus(StrEnum):
    """State of a single agent run."""

    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class AgentExecutionRequest(BaseModel):
    """Everything an agent needs to begin work on an assignment."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_id: str = Field(min_length=1)
    assignment_id: str = Field(min_length=1)
    execution_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    workspace: Path
    """Directory the agent works in. In phase 2 this is the repository root;
    phase 3 replaces it with a per-assignment worktree."""

    briefing: str
    """The rendered prompt. Persisted under ``prompts/`` so a handoff can show
    exactly what the previous agent was told."""

    predecessor_checkpoint: CheckpointManifest | None = None
    """Context carried over from the assignment being relieved."""


@dataclass(frozen=True, slots=True)
class AgentExecution:
    """A started agent run.

    A plain value object, not a live handle: each FlowMarshal command is a new
    process, so executions are reconstructed from persisted assignment state
    rather than kept in memory between invocations.
    """

    execution_id: str
    agent_id: str
    assignment_id: str
    task_id: str
    status: AgentExecutionStatus
    started_at: UtcDatetime
    workspace: Path


class ExecutableAgentAdapter(AgentAdapter, ABC):
    """An agent FlowMarshal can drive, not merely describe.

    Kept separate from :class:`~flowmarshal.domain.agents.AgentAdapter` so that
    ``flowmarshal agent list`` and ``doctor`` keep working for CLIs that cannot
    be executed yet. Callers narrow with ``isinstance`` and raise
    :class:`~flowmarshal.errors.AgentNotExecutableError` otherwise.
    """

    __slots__ = ()

    @abstractmethod
    async def start(self, request: AgentExecutionRequest) -> AgentExecution:
        """Begin an execution for ``request``.

        Raises:
            AgentExecutionError: The agent could not be started.
        """

    @abstractmethod
    async def create_checkpoint_contribution(
        self, execution: AgentExecution
    ) -> AgentCheckpointContribution:
        """Report what this execution believes it accomplished.

        Must work for an execution reconstructed from disk, not only for one
        this adapter instance started.
        """

    @abstractmethod
    async def cancel(self, execution: AgentExecution) -> None:
        """Stop the execution, leaving no orphan processes."""


@dataclass(frozen=True, slots=True)
class HandoffResult:
    """Outcome of transferring an assignment to another agent."""

    task_id: str
    source: Assignment
    target: Assignment
    checkpoint: Checkpoint
    reason: str | None = None
