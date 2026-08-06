"""Persistence of workspace metadata.

``workspaces/<id>.yaml`` is **auxiliary**, not canonical. The event log remains
the authority on what FlowMarshal intended, and ``git worktree list`` on what
actually exists. This file exists so a human can read what a workspace is
without replaying a log, and so reconciliation has a third opinion to compare
against when the other two disagree.
"""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from flowmarshal.domain.workspaces import WORKSPACE_SCHEMA_VERSION, Workspace
from flowmarshal.errors import UnsupportedSchemaError, WorkspaceError
from flowmarshal.storage.atomic_file import write_yaml_atomic
from flowmarshal.storage.layout import StorageLayout

__all__ = ["FileSystemWorkspaceRepository", "WorkspaceRepository"]

logger = logging.getLogger(__name__)


class WorkspaceRepository(ABC):
    """Stores workspace metadata alongside its task."""

    __slots__ = ()

    @abstractmethod
    async def save(self, workspace: Workspace) -> Path:
        """Write a workspace document atomically and return its path."""

    @abstractmethod
    async def load(self, task_id: str, workspace_id: str) -> Workspace | None:
        """Read one workspace, or ``None`` when its document is absent."""

    @abstractmethod
    async def list(self, task_id: str) -> tuple[Workspace, ...]:
        """Every workspace document of a task, sorted by id.

        A document that cannot be read is skipped with a warning rather than
        aborting the listing: reconciliation exists to surface exactly that, and
        it cannot run if reading throws.
        """


class FileSystemWorkspaceRepository(WorkspaceRepository):
    """YAML documents under ``<task>/workspaces/``."""

    __slots__ = ("_layout",)

    def __init__(self, layout: StorageLayout) -> None:
        self._layout = layout

    async def save(self, workspace: Workspace) -> Path:
        paths = self._layout.task(workspace.task_id)
        target = paths.workspace_file(workspace.id)
        await asyncio.to_thread(paths.create_directories)
        await asyncio.to_thread(write_yaml_atomic, target, workspace.model_dump(mode="json"))
        logger.debug("Wrote workspace %s to %s", workspace.id, target)
        return target

    async def load(self, task_id: str, workspace_id: str) -> Workspace | None:
        path = self._layout.task(task_id).workspace_file(workspace_id)
        if not path.is_file():
            return None
        return await asyncio.to_thread(_read_workspace, path)

    async def list(self, task_id: str) -> tuple[Workspace, ...]:
        directory = self._layout.task(task_id).workspaces_dir
        if not directory.is_dir():
            return ()

        found: list[Workspace] = []
        for path in sorted(directory.glob("*.yaml")):
            try:
                found.append(await asyncio.to_thread(_read_workspace, path))
            except (WorkspaceError, UnsupportedSchemaError):
                logger.warning("Workspace document %s is unreadable; skipping", path, exc_info=True)
        return tuple(found)


def _read_workspace(path: Path) -> Workspace:
    try:
        parsed: object = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise WorkspaceError(f"{path} could not be read: {exc}") from exc

    if not isinstance(parsed, dict):
        raise WorkspaceError(f"{path} must contain a YAML mapping.")

    payload: dict[str, Any] = {str(key): value for key, value in parsed.items()}
    found = payload.get("schema_version", WORKSPACE_SCHEMA_VERSION)
    if found != WORKSPACE_SCHEMA_VERSION:
        raise UnsupportedSchemaError(path, found, WORKSPACE_SCHEMA_VERSION)

    try:
        return Workspace.model_validate(payload)
    except ValidationError as exc:
        raise WorkspaceError(f"{path} is not a valid workspace document: {exc}") from exc
