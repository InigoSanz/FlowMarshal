"""On-disk layout of the storage root.

One directory per task, everything about that task inside it::

    %LOCALAPPDATA%\\FlowMarshal\\
    └── tasks\\
        └── FM-20260806-A1B2C3D4\\
            ├── task.yaml          contract, immutable
            ├── state.yaml         projection, rebuildable
            ├── events.jsonl       canonical history, append-only
            ├── checkpoints\\
            │   └── CP-XXXXXXXX\\
            ├── logs\\
            └── prompts\\
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from flowmarshal.errors import InvalidIdentifierError

__all__ = ["StorageLayout", "TaskPaths", "is_task_id"]

TASKS_DIRNAME = "tasks"
TASK_FILENAME = "task.yaml"
STATE_FILENAME = "state.yaml"
EVENTS_FILENAME = "events.jsonl"
CHECKPOINTS_DIRNAME = "checkpoints"
WORKSPACES_DIRNAME = "workspaces"
LOGS_DIRNAME = "logs"
PROMPTS_DIRNAME = "prompts"
CHECKPOINT_MANIFEST_FILENAME = "checkpoint.yaml"

#: Ids become directory names, so they are validated before they ever touch a
#: path. This is what stops a crafted id from escaping the storage root.
_TASK_ID_PATTERN = re.compile(r"^FM-\d{8}-[0-9A-Z]{4,32}$")
_CHECKPOINT_ID_PATTERN = re.compile(r"^CP-[0-9A-Z]{4,32}$")
_WORKSPACE_ID_PATTERN = re.compile(r"^WS-[0-9A-Z]{4,32}$")


def is_task_id(value: str) -> bool:
    """True when ``value`` is a well-formed task id."""
    return bool(_TASK_ID_PATTERN.match(value))


def is_checkpoint_id(value: str) -> bool:
    """True when ``value`` is a well-formed checkpoint id."""
    return bool(_CHECKPOINT_ID_PATTERN.match(value))


def is_workspace_id(value: str) -> bool:
    """True when ``value`` is a well-formed workspace id."""
    return bool(_WORKSPACE_ID_PATTERN.match(value))


@dataclass(frozen=True, slots=True)
class TaskPaths:
    """Every path belonging to one task."""

    task_id: str
    root: Path

    @property
    def task_file(self) -> Path:
        """``task.yaml``, the immutable contract."""
        return self.root / TASK_FILENAME

    @property
    def state_file(self) -> Path:
        """``state.yaml``, the cached projection."""
        return self.root / STATE_FILENAME

    @property
    def events_file(self) -> Path:
        """``events.jsonl``, the canonical history."""
        return self.root / EVENTS_FILENAME

    @property
    def checkpoints_dir(self) -> Path:
        """Directory holding one subdirectory per checkpoint."""
        return self.root / CHECKPOINTS_DIRNAME

    @property
    def workspaces_dir(self) -> Path:
        """Directory holding one metadata document per workspace."""
        return self.root / WORKSPACES_DIRNAME

    @property
    def logs_dir(self) -> Path:
        """Directory for agent output captured from phase 5 onwards."""
        return self.root / LOGS_DIRNAME

    @property
    def prompts_dir(self) -> Path:
        """Directory holding the briefing handed to each execution."""
        return self.root / PROMPTS_DIRNAME

    def checkpoint_dir(self, checkpoint_id: str) -> Path:
        """Directory for one checkpoint.

        Raises:
            InvalidIdentifierError: The id is not well-formed, and would
                therefore be an unsafe path component.
        """
        if not is_checkpoint_id(checkpoint_id):
            raise InvalidIdentifierError(checkpoint_id, "checkpoint", "CP-XXXXXXXX")
        return self.checkpoints_dir / checkpoint_id

    def checkpoint_manifest(self, checkpoint_id: str) -> Path:
        """``checkpoint.yaml`` of one checkpoint."""
        return self.checkpoint_dir(checkpoint_id) / CHECKPOINT_MANIFEST_FILENAME

    def workspace_file(self, workspace_id: str) -> Path:
        """Metadata document of one workspace.

        Raises:
            InvalidIdentifierError: The id is not well-formed, and would
                therefore be an unsafe path component.
        """
        if not is_workspace_id(workspace_id):
            raise InvalidIdentifierError(workspace_id, "workspace", "WS-XXXXXXXX")
        return self.workspaces_dir / f"{workspace_id}.yaml"

    def prompt_file(self, execution_id: str) -> Path:
        """Where an execution's briefing is stored.

        Dots are stripped along with separators: the id becomes a filename, and
        a name made of dots is a traversal attempt, not an identifier.
        """
        safe = re.sub(r"[^0-9A-Za-z_-]", "_", execution_id)
        return self.prompts_dir / f"{safe}.md"

    def create_directories(self) -> None:
        """Create the task directory tree, ignoring what already exists."""
        for directory in (
            self.root,
            self.checkpoints_dir,
            self.workspaces_dir,
            self.logs_dir,
            self.prompts_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)


@dataclass(frozen=True, slots=True)
class StorageLayout:
    """Resolves paths under the configured storage root."""

    root: Path

    @property
    def tasks_dir(self) -> Path:
        """Directory containing one subdirectory per task."""
        return self.root / TASKS_DIRNAME

    def task(self, task_id: str) -> TaskPaths:
        """Paths for one task.

        Raises:
            InvalidIdentifierError: The id is not well-formed.
        """
        if not is_task_id(task_id):
            raise InvalidIdentifierError(task_id, "task", "FM-YYYYMMDD-XXXXXXXX")
        return TaskPaths(task_id=task_id, root=self.tasks_dir / task_id)

    def task_ids(self) -> tuple[str, ...]:
        """Ids of every task directory present, sorted.

        Directories whose name is not a valid task id are skipped: the storage
        root is a user-visible folder and may accumulate unrelated files.
        """
        if not self.tasks_dir.is_dir():
            return ()
        return tuple(
            sorted(entry.name for entry in self.tasks_dir.iterdir() if _is_task_dir(entry))
        )


def _is_task_dir(entry: Path) -> bool:
    return entry.is_dir() and is_task_id(entry.name)
