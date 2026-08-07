"""Collecting what a planner is allowed to see.

Two rules shape this, and both are about restraint:

**Only what git tracks.** The inventory comes from ``git ls-files -z``, never
from walking the disk. That excludes ignored files, ``.git``, build output and
anything a symlink points at outside the repository, without a single special
case of our own.

**Only a whitelist of contents.** FlowMarshal does not read the repository's
source code. It reads a fixed list of well-known manifest files, bounded per
file and in total, and records what it had to truncate.

Everything collected is **untrusted input**. A file in the repository can
contain instructions aimed at an agent; they are context, not authority, and
they do not override FlowMarshal's rules. See ``docs/planning-context.md``.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path

from flowmarshal.application.project_files import (
    digest_text,
    load_project_instructions,
    load_verification_suite,
    project_file_digests,
)
from flowmarshal.domain.clock import Clock
from flowmarshal.domain.git import GitClient
from flowmarshal.domain.planning import (
    MAX_CONTEXT_FILE_BYTES,
    MAX_CONTEXT_TOTAL_BYTES,
    MAX_INVENTORY_ENTRIES,
    PlanningContext,
    PlanningContextSnapshot,
    RepositoryFile,
    RepositoryInventory,
)
from flowmarshal.domain.plans import acceptance_criterion_id
from flowmarshal.domain.tasks import TaskSpec, TaskState
from flowmarshal.errors import FlowMarshalError

__all__ = ["CONTEXT_FILE_WHITELIST", "PlanningContextCollector"]

logger = logging.getLogger(__name__)

#: The only files whose contents are ever read. Manifests, not source.
CONTEXT_FILE_WHITELIST: tuple[str, ...] = (
    "pyproject.toml",
    "package.json",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "Cargo.toml",
    "go.mod",
    "docker-compose.yml",
    "docker-compose.yaml",
    "compose.yaml",
    "compose.yml",
    "Makefile",
    ".flowmarshal/project.yaml",
    ".flowmarshal/verification.yaml",
)

#: Suffixes read when they sit at the repository root, for .NET solutions.
ROOT_SUFFIX_WHITELIST: tuple[str, ...] = (".sln", ".csproj")

#: Never read, whatever else says otherwise. Belt and braces: git already
#: excludes most of these, but a committed .env is depressingly common.
NEVER_READ = (
    ".env",
    ".env.local",
    ".env.production",
    "secrets.yaml",
    "secrets.yml",
    "credentials.json",
    "id_rsa",
)

#: Marker file -> technology, used instead of guessing from file extensions.
TECHNOLOGY_MARKERS: tuple[tuple[str, str], ...] = (
    ("pyproject.toml", "Python"),
    ("requirements.txt", "Python"),
    ("package.json", "Node.js"),
    ("angular.json", "Angular"),
    ("tsconfig.json", "TypeScript"),
    ("pom.xml", "Maven"),
    ("build.gradle", "Gradle"),
    ("build.gradle.kts", "Gradle"),
    ("mvnw.cmd", "Maven wrapper"),
    ("Cargo.toml", "Rust"),
    ("go.mod", "Go"),
    ("docker-compose.yml", "Docker Compose"),
    ("docker-compose.yaml", "Docker Compose"),
    ("compose.yaml", "Docker Compose"),
    ("Dockerfile", "Docker"),
    ("*.sln", ".NET"),
    ("*.csproj", ".NET"),
)


@dataclass(frozen=True, slots=True)
class ContextLimits:
    """How much the collector is allowed to gather."""

    max_file_bytes: int = MAX_CONTEXT_FILE_BYTES
    max_total_bytes: int = MAX_CONTEXT_TOTAL_BYTES
    max_inventory_entries: int = MAX_INVENTORY_ENTRIES
    max_sample_paths: int = 200


class PlanningContextCollector:
    """Builds the bounded picture of a repository that a planner receives."""

    __slots__ = ("_clock", "_git", "_limits")

    def __init__(
        self, git: GitClient, clock: Clock, *, limits: ContextLimits | None = None
    ) -> None:
        self._git = git
        self._clock = clock
        self._limits = limits or ContextLimits()

    async def collect(
        self,
        spec: TaskSpec,
        *,
        candidate_agents: list[str],
        agent_capabilities: dict[str, list[str]] | None = None,
        state: TaskState | None = None,
    ) -> PlanningContext:
        """Gather the context for one task.

        Never raises for a repository it cannot inspect: a planner given an
        empty inventory can still propose something, whereas a crash here would
        block planning entirely.
        """
        root = spec.repository.root
        tracked = await self._tracked_files(root)
        inventory = self._build_inventory(tracked)
        files, truncated, total = await self._read_whitelisted(root, tracked)

        suite = await load_verification_suite(root)
        instructions = await load_project_instructions(root)

        return PlanningContext(
            task_id=spec.id,
            title=spec.title,
            description=spec.description,
            acceptance_criteria=[
                f"{acceptance_criterion_id(index)} {text}"
                for index, text in enumerate(spec.acceptance_criteria)
            ],
            constraints=list(spec.constraints),
            repository_root=root,
            base_branch=spec.repository.base_branch,
            base_commit=spec.repository.base_commit,
            inventory=inventory,
            files=files,
            project_instructions=instructions,
            verification_check_names=[item.name for item in suite.commands] if suite else [],
            candidate_agents=list(candidate_agents),
            agent_capabilities=dict(agent_capabilities or {}),
            existing_assignment_count=len(state.assignments) if state else 0,
            existing_workspace_count=len(state.live_workspaces) if state else 0,
            collected_at=self._clock.now(),
            truncated_files=truncated,
            total_content_bytes=total,
        )

    async def snapshot(
        self, context: PlanningContext, *, plan_id: str, revision: int
    ) -> PlanningContextSnapshot:
        """Record what the planner was shown, for the revision's provenance."""
        digests = await project_file_digests(context.repository_root)
        return PlanningContextSnapshot(
            task_id=context.task_id,
            plan_id=plan_id,
            revision=revision,
            collected_at=context.collected_at,
            base_commit=context.base_commit,
            base_branch=context.base_branch,
            tracked_file_count=context.inventory.tracked_file_count,
            top_level_entries=list(context.inventory.top_level_entries),
            detected_technologies=list(context.inventory.detected_technologies),
            included_files=[item.path for item in context.files],
            truncated_files=list(context.truncated_files),
            file_digests={item.path: item.digest for item in context.files},
            instructions_digest=digests.get("instructions.md"),
            project_config_digest=digests.get("project.yaml"),
            verification_digest=digests.get("verification.yaml"),
            limits={
                "max_file_bytes": self._limits.max_file_bytes,
                "max_total_bytes": self._limits.max_total_bytes,
                "max_inventory_entries": self._limits.max_inventory_entries,
            },
            total_content_bytes=context.total_content_bytes,
        )

    # ------------------------------------------------------------------ #

    async def _tracked_files(self, root: Path) -> tuple[str, ...]:
        try:
            return await self._git.list_tracked_files(root)
        except FlowMarshalError:
            logger.warning("Could not list tracked files of %s", root, exc_info=True)
            return ()

    def _build_inventory(self, tracked: tuple[str, ...]) -> RepositoryInventory:
        limit = self._limits.max_inventory_entries
        truncated = len(tracked) > limit
        considered = tracked[:limit]

        top_level = sorted({path.split("/", 1)[0] for path in considered})
        technologies = sorted(
            {
                technology
                for marker, technology in TECHNOLOGY_MARKERS
                if _matches_marker(considered, marker)
            }
        )

        return RepositoryInventory(
            tracked_file_count=len(tracked),
            sample_paths=list(considered[: self._limits.max_sample_paths]),
            top_level_entries=top_level[:100],
            detected_technologies=technologies,
            truncated=truncated,
        )

    async def _read_whitelisted(
        self, root: Path, tracked: tuple[str, ...]
    ) -> tuple[list[RepositoryFile], list[str], int]:
        """Read only whitelisted, tracked files, within the byte budget."""
        wanted = [path for path in tracked if _is_whitelisted(path)]

        files: list[RepositoryFile] = []
        truncated: list[str] = []
        total = 0

        for relative in sorted(wanted):
            if total >= self._limits.max_total_bytes:
                truncated.append(relative)
                continue

            target = root / relative
            content, was_truncated, size = await asyncio.to_thread(
                _read_bounded, target, self._limits.max_file_bytes
            )
            if content is None:
                continue

            remaining = self._limits.max_total_bytes - total
            if len(content) > remaining:
                content = content[:remaining]
                was_truncated = True

            total += len(content)
            if was_truncated:
                truncated.append(relative)

            files.append(
                RepositoryFile(
                    path=relative,
                    content=content,
                    size_bytes=size,
                    truncated=was_truncated,
                    digest=digest_text(content),
                )
            )

        return files, truncated, total


def _matches_marker(paths: tuple[str, ...], marker: str) -> bool:
    if marker.startswith("*."):
        suffix = marker[1:]
        return any(path.endswith(suffix) for path in paths)
    return any(path == marker or path.endswith(f"/{marker}") for path in paths)


def _is_whitelisted(path: str) -> bool:
    """Whether a tracked path may have its contents read."""
    name = path.rsplit("/", 1)[-1]
    if name in NEVER_READ or name.startswith(".env"):
        return False
    if path in CONTEXT_FILE_WHITELIST:
        return True
    # Manifests nested one level down still count: a monorepo keeps them there.
    if name in CONTEXT_FILE_WHITELIST and path.count("/") <= 2:
        return True
    return "/" not in path and path.endswith(ROOT_SUFFIX_WHITELIST)


def _read_bounded(path: Path, limit: int) -> tuple[str | None, bool, int]:
    """Read at most ``limit`` bytes, tolerating any encoding.

    Symlinks are refused: git tracks the link, and following it could read a
    file outside the repository entirely.
    """
    try:
        if path.is_symlink() or not path.is_file():
            return None, False, 0
        raw = path.read_bytes()
    except OSError:
        logger.debug("Could not read %s for planning context", path, exc_info=True)
        return None, False, 0

    size = len(raw)
    truncated = size > limit
    return raw[:limit].decode("utf-8", errors="replace"), truncated, size
