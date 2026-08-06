"""Filesystem persistence: event log, task contracts, projections, checkpoints."""

from __future__ import annotations

from flowmarshal.storage.atomic_file import write_bytes_atomic, write_text_atomic, write_yaml_atomic
from flowmarshal.storage.checkpoint_repository import (
    CheckpointRepository,
    FileSystemCheckpointRepository,
)
from flowmarshal.storage.event_store import EventStore, JsonlEventStore
from flowmarshal.storage.layout import StorageLayout, TaskPaths
from flowmarshal.storage.task_repository import FileSystemTaskRepository, TaskRepository

__all__ = [
    "CheckpointRepository",
    "EventStore",
    "FileSystemCheckpointRepository",
    "FileSystemTaskRepository",
    "JsonlEventStore",
    "StorageLayout",
    "TaskPaths",
    "TaskRepository",
    "write_bytes_atomic",
    "write_text_atomic",
    "write_yaml_atomic",
]
