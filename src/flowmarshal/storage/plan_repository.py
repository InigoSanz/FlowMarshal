"""Persistence of plans and their immutable revisions.

A revision artefact is written **once** and never touched again. Its digest is
the SHA-256 of the exact bytes on disk, so an approval refers to something that
can be verified with any checksum tool (ADR-0010).

``plan.yaml`` is a convenience summary and *is* rewritten as revisions arrive;
it holds nothing the event log does not already have.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from flowmarshal.domain.planning import PlanningContextSnapshot
from flowmarshal.domain.plans import PLAN_SCHEMA_VERSION, PlanRevisionContent, TaskPlan
from flowmarshal.errors import PlanArtifactError, PlanDigestMismatchError, UnsupportedSchemaError
from flowmarshal.planning.serializer import canonical_bytes, canonical_text, digest_of
from flowmarshal.storage.atomic_file import write_bytes_atomic, write_yaml_atomic
from flowmarshal.storage.layout import StorageLayout

__all__ = ["FileSystemPlanRepository", "PlanRepository", "StoredRevision"]

logger = logging.getLogger(__name__)

#: A plan document larger than this is not a plan, it is an attachment.
MAX_ARTIFACT_BYTES = 512 * 1024


@dataclass(frozen=True, slots=True)
class StoredRevision:
    """A revision artefact that has just been written."""

    path: Path
    relative_path: str
    """Relative to the task directory, so the projection stays portable."""

    digest: str
    context_path: Path | None = None


class PlanRepository:
    """Stores plan artefacts. Abstract so the services never touch YAML."""

    __slots__ = ()

    async def write_revision(
        self,
        revision: PlanRevisionContent,
        *,
        context: PlanningContextSnapshot | None = None,
    ) -> StoredRevision:
        """Write a revision artefact and return where it landed.

        Raises:
            PlanArtifactError: The artefact already exists or could not be
                written. An existing artefact is never overwritten: revisions
                are immutable.
        """
        raise NotImplementedError

    async def read_revision(
        self, task_id: str, plan_id: str, revision: int, *, expected_digest: str | None = None
    ) -> PlanRevisionContent:
        """Read a revision artefact, optionally verifying its digest.

        Raises:
            PlanArtifactError: Missing, unreadable or invalid.
            PlanDigestMismatchError: The bytes no longer match what was recorded.
        """
        raise NotImplementedError

    async def read_context(
        self, task_id: str, plan_id: str, revision: int
    ) -> PlanningContextSnapshot | None:
        """Read the context snapshot of a revision, or ``None``."""
        raise NotImplementedError

    async def write_summary(self, plan: TaskPlan) -> Path:
        """Refresh the human-readable ``plan.yaml``."""
        raise NotImplementedError

    async def discard_revision(self, task_id: str, plan_id: str, revision: int) -> None:
        """Remove an artefact that could not be recorded.

        Only ever called on a file this operation just created; earlier
        revisions are never touched.
        """
        raise NotImplementedError

    def revision_path(self, task_id: str, plan_id: str, revision: int) -> Path:
        """Where a revision artefact lives."""
        raise NotImplementedError


class FileSystemPlanRepository(PlanRepository):
    """YAML artefacts under ``<task>/plans/<plan-id>/``."""

    __slots__ = ("_layout",)

    def __init__(self, layout: StorageLayout) -> None:
        self._layout = layout

    def revision_path(self, task_id: str, plan_id: str, revision: int) -> Path:
        return self._layout.task(task_id).plan_revision_file(plan_id, revision)

    def _relative(self, task_id: str, path: Path) -> str:
        root = self._layout.task(task_id).root
        return path.relative_to(root).as_posix()

    async def write_revision(
        self,
        revision: PlanRevisionContent,
        *,
        context: PlanningContextSnapshot | None = None,
    ) -> StoredRevision:
        paths = self._layout.task(revision.task_id)
        target = paths.plan_revision_file(revision.plan_id, revision.revision)

        if await asyncio.to_thread(target.exists):
            raise PlanArtifactError(
                f"Revision {revision.revision} of plan {revision.plan_id} already exists at "
                f"{target}. Revisions are immutable; create a new one instead."
            )

        payload = canonical_bytes(revision)
        if len(payload) > MAX_ARTIFACT_BYTES:
            raise PlanArtifactError(
                f"The plan revision is {len(payload)} bytes, over the "
                f"{MAX_ARTIFACT_BYTES} byte limit. Split the work into more, smaller plans."
            )

        try:
            await asyncio.to_thread(
                paths.plan_revisions_dir(revision.plan_id).mkdir, parents=True, exist_ok=True
            )
            await asyncio.to_thread(write_bytes_atomic, target, payload)

            context_path: Path | None = None
            if context is not None:
                context_path = paths.plan_context_file(revision.plan_id, revision.revision)
                await asyncio.to_thread(
                    write_yaml_atomic, context_path, context.model_dump(mode="json")
                )
        except OSError as exc:
            logger.warning("Could not write plan revision %s", target, exc_info=True)
            raise PlanArtifactError(f"Could not write {target}: {exc}") from exc

        return StoredRevision(
            path=target,
            relative_path=self._relative(revision.task_id, target),
            digest=digest_of(payload),
            context_path=context_path,
        )

    async def read_revision(
        self, task_id: str, plan_id: str, revision: int, *, expected_digest: str | None = None
    ) -> PlanRevisionContent:
        path = self.revision_path(task_id, plan_id, revision)
        if not await asyncio.to_thread(path.is_file):
            raise PlanArtifactError(
                f"Revision {revision} of plan {plan_id} is missing from {path}."
            )

        raw = await asyncio.to_thread(path.read_bytes)
        if expected_digest is not None:
            found = digest_of(raw)
            if found != expected_digest:
                raise PlanDigestMismatchError(plan_id, revision, expected_digest, found)

        return _parse_revision(path, raw)

    async def read_context(
        self, task_id: str, plan_id: str, revision: int
    ) -> PlanningContextSnapshot | None:
        path = self._layout.task(task_id).plan_context_file(plan_id, revision)
        if not await asyncio.to_thread(path.is_file):
            return None

        payload = await asyncio.to_thread(_read_mapping, path)
        try:
            return PlanningContextSnapshot.model_validate(payload)
        except ValidationError as exc:
            raise PlanArtifactError(f"{path} is not a valid context snapshot: {exc}") from exc

    async def write_summary(self, plan: TaskPlan) -> Path:
        paths = self._layout.task(plan.task_id)
        target = paths.plan_summary_file(plan.plan_id)
        await asyncio.to_thread(paths.plan_dir(plan.plan_id).mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(write_yaml_atomic, target, plan.model_dump(mode="json"))
        return target

    async def discard_revision(self, task_id: str, plan_id: str, revision: int) -> None:
        path = self.revision_path(task_id, plan_id, revision)
        context = self._layout.task(task_id).plan_context_file(plan_id, revision)
        await asyncio.to_thread(path.unlink, True)
        await asyncio.to_thread(context.unlink, True)
        logger.info("Discarded unrecorded plan revision %s", path)


def _parse_revision(path: Path, raw: bytes) -> PlanRevisionContent:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PlanArtifactError(f"{path} is not valid UTF-8: {exc}") from exc

    try:
        parsed: object = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise PlanArtifactError(f"{path} is not valid YAML: {exc}") from exc

    if not isinstance(parsed, dict):
        raise PlanArtifactError(f"{path} must contain a YAML mapping.")

    payload: dict[str, Any] = {str(key): value for key, value in parsed.items()}
    found = payload.get("schema_version", PLAN_SCHEMA_VERSION)
    if found != PLAN_SCHEMA_VERSION:
        raise UnsupportedSchemaError(path, found, PLAN_SCHEMA_VERSION)

    try:
        return PlanRevisionContent.model_validate(payload)
    except ValidationError as exc:
        raise PlanArtifactError(f"{path} is not a valid plan revision: {exc}") from exc


def _read_mapping(path: Path) -> dict[str, Any]:
    try:
        parsed: object = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise PlanArtifactError(f"{path} could not be read: {exc}") from exc
    if not isinstance(parsed, dict):
        raise PlanArtifactError(f"{path} must contain a YAML mapping.")
    return {str(key): value for key, value in parsed.items()}


def render_revision(revision: PlanRevisionContent) -> str:
    """Canonical YAML of a revision, for ``plan show --format yaml``."""
    return canonical_text(revision)
