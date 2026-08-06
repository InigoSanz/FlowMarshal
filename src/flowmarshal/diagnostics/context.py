"""Shared state for a single ``doctor`` run.

Four checks report on the current repository (root, branch, remote, pending
changes). Each of them running its own ``git`` commands would quadruple the
process count, so the repository snapshot is fetched once and memoised, safely
even when the checks run concurrently.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from flowmarshal.agents.registry import AgentRegistry
from flowmarshal.config.models import FlowMarshalConfig
from flowmarshal.domain.git import GitClient, GitRepositoryInfo
from flowmarshal.domain.process import ProcessRunner

__all__ = ["DiagnosticContext"]


class DiagnosticContext:
    """Everything the checks need, plus a memoised repository lookup."""

    __slots__ = ("_git", "_lock", "_repository", "_resolved", "config", "cwd", "registry", "runner")

    def __init__(
        self,
        *,
        cwd: Path,
        config: FlowMarshalConfig,
        runner: ProcessRunner,
        git: GitClient,
        registry: AgentRegistry,
    ) -> None:
        self.cwd = cwd
        self.config = config
        self.runner = runner
        self.registry = registry
        self._git = git
        self._lock = asyncio.Lock()
        self._resolved = False
        self._repository: GitRepositoryInfo | None = None

    @property
    def git(self) -> GitClient:
        """The Git client backing this run."""
        return self._git

    async def repository(self) -> GitRepositoryInfo | None:
        """Repository containing :attr:`cwd`, or ``None`` when there is none.

        The result is computed once per context, including the ``None`` case.
        """
        async with self._lock:
            if not self._resolved:
                self._repository = await self._git.describe(self.cwd)
                self._resolved = True
        return self._repository
