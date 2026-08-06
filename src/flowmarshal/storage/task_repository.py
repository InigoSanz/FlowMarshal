"""Persistence of task contracts and projected state."""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from flowmarshal.domain.tasks import TASK_SCHEMA_VERSION, TaskSpec, TaskState
from flowmarshal.errors import (
    ConfigurationError,
    InvalidIdentifierError,
    TaskAlreadyExistsError,
    TaskNotFoundError,
    UnsupportedSchemaError,
)
from flowmarshal.storage.atomic_file import write_yaml_atomic
from flowmarshal.storage.layout import StorageLayout, TaskPaths

__all__ = ["FileSystemTaskRepository", "TaskRepository"]

logger = logging.getLogger(__name__)


class TaskRepository(ABC):
    """Stores task contracts, projections and briefings."""

    __slots__ = ()

    @abstractmethod
    def paths(self, task_id: str) -> TaskPaths:
        """Resolve the on-disk paths of a task."""

    @abstractmethod
    def task_ids(self) -> tuple[str, ...]:
        """Ids of every stored task, sorted."""

    @abstractmethod
    def exists(self, task_id: str) -> bool:
        """True when the task directory and contract exist."""

    @abstractmethod
    async def create(self, spec: TaskSpec) -> TaskPaths:
        """Create the task directory and write its immutable contract.

        Raises:
            TaskAlreadyExistsError: A contract already exists for that id.
        """

    @abstractmethod
    async def load_spec(self, task_id: str) -> TaskSpec:
        """Read ``task.yaml``.

        Raises:
            TaskNotFoundError: No contract exists for that id.
            ConfigurationError: The contract is unreadable or invalid.
        """

    @abstractmethod
    async def load_state(self, task_id: str) -> TaskState | None:
        """Read the cached projection, or ``None`` when it is absent.

        A missing cache is not an error: it is rebuilt from the event log.
        """

    @abstractmethod
    async def save_state(self, state: TaskState) -> None:
        """Replace the cached projection atomically."""

    @abstractmethod
    async def save_briefing(self, task_id: str, execution_id: str, text: str) -> Path:
        """Persist the prompt handed to an execution and return its path."""


class FileSystemTaskRepository(TaskRepository):
    """YAML on the local filesystem, with atomic replacement for mutable files."""

    __slots__ = ("_layout",)

    def __init__(self, layout: StorageLayout) -> None:
        self._layout = layout

    @property
    def layout(self) -> StorageLayout:
        """The storage layout this repository writes into."""
        return self._layout

    def paths(self, task_id: str) -> TaskPaths:
        return self._layout.task(task_id)

    def task_ids(self) -> tuple[str, ...]:
        return self._layout.task_ids()

    def exists(self, task_id: str) -> bool:
        try:
            return self._layout.task(task_id).task_file.is_file()
        except InvalidIdentifierError:
            return False

    async def create(self, spec: TaskSpec) -> TaskPaths:
        paths = self._layout.task(spec.id)
        if paths.task_file.exists():
            raise TaskAlreadyExistsError(spec.id, paths.task_file)

        await asyncio.to_thread(paths.create_directories)
        await asyncio.to_thread(write_yaml_atomic, paths.task_file, spec.model_dump(mode="json"))
        logger.debug("Created task %s at %s", spec.id, paths.root)
        return paths

    async def load_spec(self, task_id: str) -> TaskSpec:
        paths = self._layout.task(task_id)
        if not paths.task_file.is_file():
            raise TaskNotFoundError(task_id, self._layout.tasks_dir)

        payload = await asyncio.to_thread(_read_yaml_mapping, paths.task_file)
        _require_supported_schema(paths.task_file, payload)
        try:
            return TaskSpec.model_validate(payload)
        except ValidationError as exc:
            raise ConfigurationError(
                f"is not a valid task contract: {_summarise(exc)}", path=paths.task_file
            ) from exc

    async def load_state(self, task_id: str) -> TaskState | None:
        paths = self._layout.task(task_id)
        if not paths.state_file.is_file():
            return None

        payload = await asyncio.to_thread(_read_yaml_mapping, paths.state_file)
        _require_supported_schema(paths.state_file, payload)
        try:
            return TaskState.model_validate(payload)
        except ValidationError as exc:
            raise ConfigurationError(
                f"is not a valid task state: {_summarise(exc)}. "
                f"Run 'flowmarshal task rebuild-state {task_id}' to regenerate it "
                f"from the event log.",
                path=paths.state_file,
            ) from exc

    async def save_state(self, state: TaskState) -> None:
        paths = self._layout.task(state.task_id)
        await asyncio.to_thread(paths.create_directories)
        await asyncio.to_thread(write_yaml_atomic, paths.state_file, state.model_dump(mode="json"))

    async def save_briefing(self, task_id: str, execution_id: str, text: str) -> Path:
        paths = self._layout.task(task_id)
        target = paths.prompt_file(execution_id)
        await asyncio.to_thread(paths.create_directories)
        await asyncio.to_thread(_write_text, target, text)
        return target


def _write_text(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


def _read_yaml_mapping(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigurationError(f"could not be read: {exc}", path=path) from exc

    try:
        parsed: object = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ConfigurationError(f"is not valid YAML: {exc}", path=path) from exc

    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        raise ConfigurationError(
            f"must contain a YAML mapping, found {type(parsed).__name__}", path=path
        )
    return {str(key): value for key, value in parsed.items()}


def _require_supported_schema(path: Path, payload: dict[str, Any]) -> None:
    """Refuse documents written by a newer FlowMarshal."""
    found = payload.get("schema_version", TASK_SCHEMA_VERSION)
    if found != TASK_SCHEMA_VERSION:
        raise UnsupportedSchemaError(path, found, TASK_SCHEMA_VERSION)


def _summarise(exc: ValidationError) -> str:
    parts: list[str] = []
    for error in exc.errors()[:5]:
        location = ".".join(str(item) for item in error["loc"]) or "<root>"
        parts.append(f"{location}: {error['msg']}")
    return "; ".join(parts)
