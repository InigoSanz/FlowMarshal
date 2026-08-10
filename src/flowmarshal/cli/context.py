"""Composition root.

Command modules receive a fully wired :class:`AppContext`; they never construct
a runner, a Git client or an adapter themselves. Swapping any of those for a
double is therefore a one-line change in a test.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import typer
from rich.console import Console

from flowmarshal.agents.registry import AgentRegistry, build_registry
from flowmarshal.application.capabilities import AgentCapabilityService
from flowmarshal.application.dependencies import TaskServices
from flowmarshal.application.supervisor import AgentExecutionSupervisor
from flowmarshal.config.loader import (
    ConfigurationLoader,
    LoadedConfiguration,
    YamlConfigurationLoader,
)
from flowmarshal.config.models import FlowMarshalConfig
from flowmarshal.config.paths import find_project_dir
from flowmarshal.domain.clock import Clock, SystemClock
from flowmarshal.domain.events import TaskEventFactory
from flowmarshal.domain.git import GitClient
from flowmarshal.domain.ids import IdGenerator, SecretsIdGenerator
from flowmarshal.domain.process import ProcessRunner
from flowmarshal.domain.redaction import (
    RedactionPolicy,
    default_redaction_patterns,
    default_secret_flags,
)
from flowmarshal.errors import FlowMarshalError
from flowmarshal.git.cli_client import GitCliClient
from flowmarshal.processes.asyncio_runner import AsyncioProcessRunner
from flowmarshal.projection.task_projector import TaskProjector
from flowmarshal.storage.checkpoint_repository import FileSystemCheckpointRepository
from flowmarshal.storage.event_store import JsonlEventStore
from flowmarshal.storage.execution_repository import (
    ExecutionRepository,
    FileSystemExecutionRepository,
)
from flowmarshal.storage.layout import StorageLayout
from flowmarshal.storage.lease import FileTaskLeaseManager, TaskLeaseManager
from flowmarshal.storage.plan_repository import FileSystemPlanRepository, PlanRepository
from flowmarshal.storage.task_repository import FileSystemTaskRepository
from flowmarshal.storage.workspace_paths import WORKTREE_DIRNAME, WorkspacePathPolicy
from flowmarshal.storage.workspace_repository import FileSystemWorkspaceRepository

__all__ = ["AppContext", "build_context", "handled_errors"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AppContext:
    """Everything a command needs, resolved once per invocation."""

    cwd: Path
    project_root: Path | None
    """Directory containing ``.flowmarshal``, or ``None`` when uninitialised."""

    loaded: LoadedConfiguration
    runner: ProcessRunner
    git: GitClient
    registry: AgentRegistry
    layout: StorageLayout
    services: TaskServices
    """Dependencies for the task use cases, wired once per invocation."""

    workspace_paths: WorkspacePathPolicy
    """Where worktrees go, and the whitelist guarding destructive operations."""

    plans: PlanRepository
    """Immutable plan revision artefacts."""

    executions: ExecutionRepository
    """Per-execution logs, records and results."""

    leases: TaskLeaseManager
    """Single-writer lease, so two FlowMarshal processes cannot both mutate a task."""

    capabilities: AgentCapabilityService
    """Observed agent capabilities, probed once per invocation."""

    def supervisor(self) -> AgentExecutionSupervisor:
        """Build the execution supervisor for this invocation."""
        return AgentExecutionSupervisor(
            self.services,
            self.executions,
            self.capabilities,
            self.runner,
            settings=self.config.execution,
            policy=self.redaction,
        )

    @property
    def redaction(self) -> RedactionPolicy:
        """Redaction policy: the built-in patterns plus whatever was configured."""
        settings = self.config.execution
        return RedactionPolicy(
            patterns=(*default_redaction_patterns(), *settings.redaction_patterns),
            secret_flags=(*default_secret_flags(), *settings.secret_flags),
        )

    @property
    def config(self) -> FlowMarshalConfig:
        """The effective configuration."""
        return self.loaded.config


def build_context(
    cwd: Path | None = None,
    *,
    loader: ConfigurationLoader | None = None,
    clock: Clock | None = None,
    ids: IdGenerator | None = None,
) -> AppContext:
    """Wire the application for one command invocation.

    The project root is found by walking up for a ``.flowmarshal`` directory. That
    is a pure filesystem lookup, so configuration loading never depends on git
    being installed - which matters because ``doctor`` must work without it.

    Args:
        cwd: Directory the command was invoked from.
        loader: Configuration loader, overridable in tests.
        clock: Time source. Tests pin it so timestamps are reproducible.
        ids: Identifier generator. Tests pin it so ids are reproducible.
    """
    resolved_cwd = (cwd or Path.cwd()).absolute()
    project_root = find_project_dir(resolved_cwd)

    loaded = (loader or YamlConfigurationLoader()).load(project_root)
    runner = AsyncioProcessRunner(
        kill_grace_seconds=loaded.config.processes.kill_grace_seconds,
    )
    resolved_clock = clock or SystemClock()
    resolved_ids = ids or SecretsIdGenerator()

    git = GitCliClient(runner)
    registry = build_registry(loaded.config, runner, clock=resolved_clock)
    layout = StorageLayout(root=loaded.config.storage.root)
    repository = FileSystemTaskRepository(layout)

    workspace_paths = WorkspacePathPolicy(
        # A configured root wins; otherwise a single-letter directory under the
        # storage root, because every character counts against MAX_PATH.
        root=loaded.config.workspace.root or layout.root / WORKTREE_DIRNAME,
        warning_threshold=loaded.config.workspace.path_warning_threshold,
    )

    services = TaskServices(
        repository=repository,
        events=JsonlEventStore(layout),
        checkpoints=FileSystemCheckpointRepository(layout),
        workspaces=FileSystemWorkspaceRepository(layout),
        projector=TaskProjector(),
        registry=registry,
        git=git,
        clock=resolved_clock,
        ids=resolved_ids,
        event_factory=TaskEventFactory(resolved_clock, resolved_ids),
        workspace_paths=workspace_paths,
    )

    return AppContext(
        cwd=resolved_cwd,
        project_root=project_root,
        loaded=loaded,
        runner=runner,
        git=git,
        registry=registry,
        layout=layout,
        services=services,
        workspace_paths=workspace_paths,
        plans=FileSystemPlanRepository(layout),
        executions=FileSystemExecutionRepository(layout),
        leases=FileTaskLeaseManager(layout, resolved_clock),
        capabilities=AgentCapabilityService(registry, resolved_clock),
    )


@contextlib.contextmanager
def handled_errors(console: Console) -> Iterator[None]:
    """Turn an expected :class:`FlowMarshalError` into a message and an exit code.

    Unexpected exceptions are left alone: a traceback is the right output for a
    bug in FlowMarshal itself.
    """
    try:
        yield
    except FlowMarshalError as exc:
        logger.debug("Command failed", exc_info=True)
        console.print(f"[bold red]Error:[/] {exc}")
        raise typer.Exit(exc.exit_code) from exc
