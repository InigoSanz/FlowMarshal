"""Shared dependencies for the task services.

Bundled into one frozen value rather than threaded through eight constructor
arguments each. Swapping the clock, the id generator or the event store for a
double is a single substitution here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from flowmarshal.agents.registry import AgentRegistry
from flowmarshal.domain.clock import Clock
from flowmarshal.domain.events import TaskEvent, TaskEventFactory
from flowmarshal.domain.execution import ExecutableAgentAdapter
from flowmarshal.domain.git import GitClient
from flowmarshal.domain.ids import IdGenerator
from flowmarshal.domain.tasks import TaskState
from flowmarshal.errors import AgentNotExecutableError
from flowmarshal.projection.task_projector import TaskProjector
from flowmarshal.storage.checkpoint_repository import CheckpointRepository
from flowmarshal.storage.event_store import EventStore
from flowmarshal.storage.locks import KeyedLocks
from flowmarshal.storage.task_repository import TaskRepository
from flowmarshal.storage.workspace_paths import WorkspacePathPolicy
from flowmarshal.storage.workspace_repository import WorkspaceRepository

__all__ = ["TaskServices"]


@dataclass(frozen=True, slots=True)
class TaskServices:
    """Everything the task use cases need."""

    repository: TaskRepository
    events: EventStore
    checkpoints: CheckpointRepository
    workspaces: WorkspaceRepository
    projector: TaskProjector
    registry: AgentRegistry
    git: GitClient
    clock: Clock
    ids: IdGenerator
    event_factory: TaskEventFactory
    workspace_paths: WorkspacePathPolicy
    workspace_locks: KeyedLocks = field(default_factory=KeyedLocks)
    """Serialises workspace preparation and removal, one lock per task.

    Keyed rather than global: two tasks must never wait on each other. The
    guarantee is within a single process, as declared in ADR-0006.
    """

    async def read_events(self, task_id: str) -> tuple[TaskEvent, ...]:
        """Read the canonical log of a task."""
        return await self.events.read(task_id)

    async def project(self, task_id: str) -> TaskState:
        """Project the current state without touching the cache."""
        return self.projector.project(await self.read_events(task_id))

    async def refresh_state(self, task_id: str) -> TaskState:
        """Project the state and write it back to ``state.yaml``.

        Called after every append. The cache is only ever a convenience: if
        this write fails the log is still complete and ``task rebuild-state``
        restores the projection.
        """
        state = await self.project(task_id)
        await self.repository.save_state(state)
        return state

    async def workspace_cwd(self, task_id: str, assignment_id: str) -> Path:
        """Directory an assignment's agent works in.

        The isolated worktree when the assignment has one, and the main
        checkout otherwise. Phase 2 assignments have none, and FlowMarshal
        still has to be able to read them.
        """
        state = await self.project(task_id)
        workspace = state.workspace_for(assignment_id)
        if workspace is not None and not workspace.is_removed:
            return workspace.worktree_path
        spec = await self.repository.load_spec(task_id)
        return spec.repository.root

    def executable_agent(self, agent_id: str) -> ExecutableAgentAdapter:
        """Resolve an agent that FlowMarshal can actually run.

        Raises:
            UnknownAgentError: The id is not registered.
            AgentNotExecutableError: The agent exists but only supports
                diagnostics in this phase.
        """
        adapter = self.registry.get(agent_id)
        if not isinstance(adapter, ExecutableAgentAdapter):
            raise AgentNotExecutableError(agent_id)
        return adapter
