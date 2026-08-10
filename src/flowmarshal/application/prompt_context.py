"""Assembling everything an agent's briefing needs, from the current state.

Kept apart from :class:`~flowmarshal.application.execution_prompt.ExecutionPromptBuilder`
on purpose: gathering (which reads state, Git and project files) and rendering
(which is pure) are different jobs, and only one of them needs mocking to test
the other.
"""

from __future__ import annotations

import logging
from pathlib import Path

from flowmarshal.application.dependencies import TaskServices
from flowmarshal.application.execution_prompt import PromptContext
from flowmarshal.application.project_files import (
    load_project_instructions,
    load_verification_suite,
)
from flowmarshal.domain.assignments import Assignment, AssignmentStatus
from flowmarshal.domain.checkpoints import CheckpointManifest
from flowmarshal.domain.git import GitEvidence
from flowmarshal.domain.runs import ExecutionTrigger
from flowmarshal.domain.tasks import TaskState
from flowmarshal.errors import FlowMarshalError

__all__ = ["build_prompt_context"]

logger = logging.getLogger(__name__)


async def build_prompt_context(
    services: TaskServices,
    task_id: str,
    assignment: Assignment,
    *,
    trigger: ExecutionTrigger = ExecutionTrigger.RUN,
    user_message: str | None = None,
) -> PromptContext:
    """Collect the context for one assignment's next turn.

    Tolerant by design: a checkpoint that cannot be read, a worktree Git will
    not describe, or a missing instructions file each degrade the briefing
    rather than stopping the run.
    """
    spec = await services.repository.load_spec(task_id)
    state = await services.project(task_id)
    current = state.assignment(assignment.assignment_id) or assignment

    workspace = state.workspace_for(current.assignment_id)
    workspace_path = workspace.worktree_path if workspace else spec.repository.root

    suite = await load_verification_suite(spec.repository.root)
    checks = tuple(item.name for item in suite.commands) if suite else ()
    if current.verification_checks:
        checks = tuple(current.verification_checks)

    return PromptContext(
        spec=spec,
        assignment=current,
        workspace_path=workspace_path,
        branch=workspace.branch_name if workspace else None,
        planned=None,
        dependencies=_dependency_reports(state, current),
        checkpoint=await _latest_checkpoint(services, task_id, current),
        git_evidence=await _git_evidence(services, workspace_path),
        project_instructions=await load_project_instructions(spec.repository.root),
        verification_checks=checks,
        user_message=user_message,
        previous_outcome=_previous_outcome(state, current),
        predecessor=(
            (current.predecessor_assignment_id, current.predecessor_agent_id or "unknown")
            if current.predecessor_assignment_id
            else None
        ),
        extra_notes=(f"trigger: {trigger.value}",),
    )


def _dependency_reports(
    state: TaskState, assignment: Assignment
) -> tuple[tuple[str, str, str], ...]:
    """What each dependency reported, for the briefing.

    A dependency that has not completed is still listed, with its real status:
    the agent is better off knowing that something it relies on is unfinished
    than inferring it from missing code.
    """
    reports: list[tuple[str, str, str]] = []
    for dependency_id in assignment.depends_on:
        dependency = state.assignment(dependency_id)
        if dependency is None:
            continue
        summary = dependency.completion_summary or (
            "completed without a summary"
            if dependency.status is AssignmentStatus.COMPLETED
            else f"currently {dependency.status.value}"
        )
        reports.append((dependency.assignment_id, dependency.agent_id, summary))
    return tuple(reports)


def _previous_outcome(state: TaskState, assignment: Assignment) -> str | None:
    """A one-line account of how this assignment's last turn ended."""
    latest = state.latest_execution(assignment.assignment_id)
    if latest is None:
        return None

    parts = [f"execution {latest.execution_id} ended as {latest.status.value}"]
    if latest.outcome is not None:
        parts.append(f"({latest.outcome.value})")
    if latest.summary:
        parts.append(f"- it reported: {latest.summary}")
    if latest.blocked_detail:
        parts.append(f"- blocked because: {latest.blocked_detail}")
    return " ".join(parts)


async def _latest_checkpoint(
    services: TaskServices, task_id: str, assignment: Assignment
) -> CheckpointManifest | None:
    """The most recent checkpoint relevant to this assignment, if any."""
    state = await services.project(task_id)
    relevant = {assignment.assignment_id, assignment.predecessor_assignment_id}
    candidates = [item for item in state.checkpoints if item.assignment_id in relevant]
    if not candidates:
        return None

    try:
        return await services.checkpoints.load(task_id, candidates[-1].checkpoint_id)
    except FlowMarshalError:
        logger.warning("Could not read the latest checkpoint of %s", task_id, exc_info=True)
        return None


async def _git_evidence(services: TaskServices, workspace_path: Path) -> GitEvidence | None:
    """A cheap snapshot of the worktree the agent is about to enter."""
    try:
        changes = await services.git.status_changes(workspace_path)
        head = await services.git.head_commit(workspace_path)
        branch = await services.git.current_branch(workspace_path)
    except FlowMarshalError:
        logger.debug("Could not describe %s for the briefing", workspace_path, exc_info=True)
        return None

    return GitEvidence(
        repository_root=workspace_path,
        branch=branch,
        head_commit=head,
        changes=list(changes),
    )
