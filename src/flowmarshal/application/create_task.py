"""Use case: create a task."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from flowmarshal.application.dependencies import TaskServices
from flowmarshal.domain.events import TaskCreatedPayload
from flowmarshal.domain.tasks import RepositoryRef, TaskSpec, TaskState
from flowmarshal.errors import NotAGitRepositoryError
from flowmarshal.storage.layout import TaskPaths

__all__ = ["CreateTaskService", "CreatedTask", "NewTaskRequest"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class NewTaskRequest:
    """What the user asked for on the command line."""

    title: str
    cwd: Path
    description: str | None = None
    base_branch: str | None = None
    acceptance_criteria: tuple[str, ...] = field(default_factory=tuple)
    constraints: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class CreatedTask:
    """Result of creating a task."""

    spec: TaskSpec
    state: TaskState
    paths: TaskPaths


class CreateTaskService:
    """Writes the contract, records ``TASK_CREATED`` and builds the projection.

    A task is always anchored to a repository: recording the branch and commit
    it started from is what lets a checkpoint months later say what changed.
    """

    __slots__ = ("_services",)

    def __init__(self, services: TaskServices) -> None:
        self._services = services

    async def execute(self, request: NewTaskRequest) -> CreatedTask:
        """Create the task.

        Raises:
            NotAGitRepositoryError: ``request.cwd`` is not inside a repository.
            TaskAlreadyExistsError: The generated id collides with an existing task.
        """
        services = self._services

        root = await services.git.repository_root(request.cwd)
        if root is None:
            raise NotAGitRepositoryError(request.cwd)

        branch = await services.git.current_branch(root)
        head = await services.git.head_commit(root)

        acceptance = _deduplicate(request.acceptance_criteria)
        constraints = _deduplicate(request.constraints)

        created_at = services.clock.now()
        spec = TaskSpec(
            id=services.ids.new_task_id(created_at),
            title=request.title,
            description=request.description,
            created_at=created_at,
            repository=RepositoryRef(
                root=root,
                base_branch=request.base_branch or branch,
                base_commit=head,
            ),
            acceptance_criteria=acceptance,
            constraints=constraints,
        )

        paths = await services.repository.create(spec)

        await services.events.append(
            spec.id,
            services.event_factory.task_created(
                spec.id,
                TaskCreatedPayload(
                    title=spec.title,
                    description=spec.description,
                    repository_root=spec.repository.root,
                    base_branch=spec.repository.base_branch,
                    base_commit=spec.repository.base_commit,
                    acceptance_criteria=acceptance,
                    constraints=constraints,
                ),
            ),
        )

        state = await services.refresh_state(spec.id)
        logger.debug("Created task %s at %s", spec.id, paths.root)
        return CreatedTask(spec=spec, state=state, paths=paths)


def _deduplicate(values: tuple[str, ...]) -> list[str]:
    """Drop blanks and repeats while preserving the order the user typed.

    Repeating ``--acceptance`` with the same text is a copy-paste slip, not an
    instruction to record it twice.
    """
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        cleaned = value.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        result.append(cleaned)
    return result
