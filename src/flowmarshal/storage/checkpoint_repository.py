"""Persistence of checkpoints.

A checkpoint is a directory, not a file: the manifest is YAML meant to be read,
while the diffs are patches meant to be fed to ``git apply``. Embedding a patch
in YAML would re-quote it on every rewrite and make it useless without
extraction.
"""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from flowmarshal.domain.checkpoints import (
    CHECKPOINT_SCHEMA_VERSION,
    STAGED_PATCH_FILENAME,
    WORKING_PATCH_FILENAME,
    Checkpoint,
    CheckpointManifest,
)
from flowmarshal.errors import CheckpointError, UnsupportedSchemaError
from flowmarshal.storage.atomic_file import write_bytes_atomic, write_yaml_atomic
from flowmarshal.storage.layout import StorageLayout

__all__ = ["CheckpointRepository", "FileSystemCheckpointRepository"]

logger = logging.getLogger(__name__)


class CheckpointRepository(ABC):
    """Stores checkpoint manifests and their patches."""

    __slots__ = ()

    @abstractmethod
    async def save(
        self,
        manifest: CheckpointManifest,
        *,
        working_patch: bytes,
        staged_patch: bytes,
    ) -> Checkpoint:
        """Write a checkpoint directory and return it.

        Empty patches are not written at all: a zero-byte ``working.patch``
        would be indistinguishable from a capture that failed.

        Raises:
            CheckpointError: The directory or its files could not be written.
        """

    @abstractmethod
    async def load(self, task_id: str, checkpoint_id: str) -> CheckpointManifest:
        """Read one checkpoint manifest.

        Raises:
            CheckpointError: The manifest is missing, unreadable or invalid.
        """

    @abstractmethod
    def directory(self, task_id: str, checkpoint_id: str) -> Path:
        """Where a checkpoint lives."""


class FileSystemCheckpointRepository(CheckpointRepository):
    """Writes checkpoints under ``<task>/checkpoints/<checkpoint-id>/``."""

    __slots__ = ("_layout",)

    def __init__(self, layout: StorageLayout) -> None:
        self._layout = layout

    def directory(self, task_id: str, checkpoint_id: str) -> Path:
        return self._layout.task(task_id).checkpoint_dir(checkpoint_id)

    async def save(
        self,
        manifest: CheckpointManifest,
        *,
        working_patch: bytes,
        staged_patch: bytes,
    ) -> Checkpoint:
        directory = self.directory(manifest.task_id, manifest.checkpoint_id)

        try:
            await asyncio.to_thread(directory.mkdir, parents=True, exist_ok=True)

            if working_patch:
                await asyncio.to_thread(
                    write_bytes_atomic, directory / WORKING_PATCH_FILENAME, working_patch
                )
            if staged_patch:
                await asyncio.to_thread(
                    write_bytes_atomic, directory / STAGED_PATCH_FILENAME, staged_patch
                )

            await asyncio.to_thread(
                write_yaml_atomic,
                directory / "checkpoint.yaml",
                manifest.model_dump(mode="json"),
            )
        except OSError as exc:
            logger.warning("Could not write checkpoint %s", manifest.checkpoint_id, exc_info=True)
            raise CheckpointError(
                f"Could not write checkpoint {manifest.checkpoint_id} to {directory}: {exc}. "
                f"No event was recorded, so the checkpoint does not exist."
            ) from exc

        logger.debug("Wrote checkpoint %s to %s", manifest.checkpoint_id, directory)
        return Checkpoint(manifest=manifest, directory=directory)

    async def load(self, task_id: str, checkpoint_id: str) -> CheckpointManifest:
        path = self._layout.task(task_id).checkpoint_manifest(checkpoint_id)
        if not path.is_file():
            raise CheckpointError(f"Checkpoint manifest {path} does not exist.")

        payload = await asyncio.to_thread(_read_yaml_mapping, path)
        found = payload.get("schema_version", CHECKPOINT_SCHEMA_VERSION)
        if found != CHECKPOINT_SCHEMA_VERSION:
            raise UnsupportedSchemaError(path, found, CHECKPOINT_SCHEMA_VERSION)

        try:
            return CheckpointManifest.model_validate(payload)
        except ValidationError as exc:
            raise CheckpointError(f"{path} is not a valid checkpoint manifest: {exc}") from exc


def _read_yaml_mapping(path: Path) -> dict[str, Any]:
    try:
        parsed: object = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise CheckpointError(f"{path} could not be read: {exc}") from exc

    if not isinstance(parsed, dict):
        raise CheckpointError(f"{path} must contain a YAML mapping.")
    return {str(key): value for key, value in parsed.items()}
