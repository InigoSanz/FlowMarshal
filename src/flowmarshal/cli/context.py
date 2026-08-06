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
from flowmarshal.config.loader import (
    ConfigurationLoader,
    LoadedConfiguration,
    YamlConfigurationLoader,
)
from flowmarshal.config.models import FlowMarshalConfig
from flowmarshal.config.paths import find_project_dir
from flowmarshal.domain.git import GitClient
from flowmarshal.domain.process import ProcessRunner
from flowmarshal.errors import FlowMarshalError
from flowmarshal.git.cli_client import GitCliClient
from flowmarshal.processes.asyncio_runner import AsyncioProcessRunner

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

    @property
    def config(self) -> FlowMarshalConfig:
        """The effective configuration."""
        return self.loaded.config


def build_context(
    cwd: Path | None = None,
    *,
    loader: ConfigurationLoader | None = None,
) -> AppContext:
    """Wire the application for one command invocation.

    The project root is found by walking up for a ``.flowmarshal`` directory. That
    is a pure filesystem lookup, so configuration loading never depends on git
    being installed - which matters because ``doctor`` must work without it.
    """
    resolved_cwd = (cwd or Path.cwd()).absolute()
    project_root = find_project_dir(resolved_cwd)

    loaded = (loader or YamlConfigurationLoader()).load(project_root)
    runner = AsyncioProcessRunner(
        kill_grace_seconds=loaded.config.processes.kill_grace_seconds,
    )

    return AppContext(
        cwd=resolved_cwd,
        project_root=project_root,
        loaded=loaded,
        runner=runner,
        git=GitCliClient(runner),
        registry=build_registry(loaded.config, runner),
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
