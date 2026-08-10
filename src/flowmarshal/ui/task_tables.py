"""Rich renderings for the task lifecycle commands."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from rich.box import SIMPLE_HEAD
from rich.console import Console
from rich.table import Table

from flowmarshal.application.create_checkpoint import CapturedCheckpoint
from flowmarshal.application.create_task import CreatedTask
from flowmarshal.application.queries import TaskSummary, TaskView
from flowmarshal.application.rebuild_state import RebuildOutcome
from flowmarshal.application.start_assignment import StartedAssignment
from flowmarshal.domain.assignments import AssignmentStatus
from flowmarshal.domain.events import (
    AgentExecutionBlockedEvent,
    AgentExecutionFinishedEvent,
    AgentExecutionStartedEvent,
    AssignmentCompletedEvent,
    AssignmentCreatedEvent,
    AssignmentStartedEvent,
    CheckpointCreatedEvent,
    PlanApprovedEvent,
    PlanProposedEvent,
    PlanRejectedEvent,
    PlanRevisedEvent,
    TaskCreatedEvent,
    TaskEvent,
    TaskStatusChangedEvent,
    WorkspacePreparedEvent,
    WorkspaceRemovedEvent,
)
from flowmarshal.domain.execution import HandoffResult
from flowmarshal.domain.tasks import TaskStatus

__all__ = [
    "render_checkpoint",
    "render_events",
    "render_handoff",
    "render_rebuild",
    "render_started_assignment",
    "render_status",
    "render_task_created",
    "render_task_list",
    "render_task_view",
]

_TASK_STATUS_STYLES: dict[TaskStatus, str] = {
    TaskStatus.CREATED: "cyan",
    TaskStatus.ACTIVE: "bold green",
    TaskStatus.COMPLETED: "green",
    TaskStatus.FAILED: "bold red",
    TaskStatus.CANCELLED: "dim",
}

_ASSIGNMENT_STATUS_STYLES: dict[AssignmentStatus, str] = {
    AssignmentStatus.PENDING: "dim",
    AssignmentStatus.READY: "cyan",
    AssignmentStatus.RUNNING: "bold green",
    AssignmentStatus.WAITING_FOR_USER: "yellow",
    AssignmentStatus.COMPLETED: "green",
    AssignmentStatus.FAILED: "bold red",
    AssignmentStatus.BLOCKED: "yellow",
    AssignmentStatus.BLOCKED_QUOTA: "magenta",
    AssignmentStatus.HANDED_OFF: "blue",
    AssignmentStatus.CANCELLED: "dim",
}


def _moment(value: datetime | None) -> str:
    """Render a timestamp compactly, in UTC."""
    if value is None:
        return "-"
    return value.strftime("%Y-%m-%d %H:%M:%SZ")


def _task_status(status: TaskStatus | None) -> str:
    if status is None:
        return "[red]UNREADABLE[/]"
    return f"[{_TASK_STATUS_STYLES[status]}]{status.value}[/]"


def _assignment_status(status: AssignmentStatus) -> str:
    return f"[{_ASSIGNMENT_STATUS_STYLES[status]}]{status.value}[/]"


def render_task_created(console: Console, created: CreatedTask) -> None:
    """Confirm a new task, leading with the id the user will need next."""
    console.print(f"[bold green]Created[/] [bold]{created.spec.id}[/]  {created.spec.title}")
    console.print(f"  repository   {created.spec.repository.root}")
    console.print(f"  base branch  {created.spec.repository.base_branch or '(detached HEAD)'}")
    console.print(f"  base commit  {created.spec.repository.base_commit or '(no commits yet)'}")
    console.print(f"  storage      {created.paths.root}")
    console.print(f"\n[dim]Next: flowmarshal task start {created.spec.id} --agent fake[/]")


def render_task_list(console: Console, summaries: Sequence[TaskSummary]) -> None:
    """Render ``flowmarshal task list``."""
    if not summaries:
        console.print("[dim]No tasks yet. Create one with 'flowmarshal task create \"...\"'.[/]")
        return

    table = Table(box=SIMPLE_HEAD, expand=False, pad_edge=False)
    table.add_column("Task", style="bold", no_wrap=True)
    table.add_column("Title", overflow="fold")
    table.add_column("Status", no_wrap=True)
    table.add_column("Repository", overflow="fold")
    table.add_column("Created", no_wrap=True)
    table.add_column("Asg", justify="right", no_wrap=True)
    table.add_column("Last event", no_wrap=True)

    for summary in summaries:
        if summary.is_broken:
            # Shown, not hidden: a task that cannot be read is exactly the one
            # that needs attention.
            table.add_row(
                summary.task_id,
                f"[red]{summary.error}[/]",
                "[bold red]ERROR[/]",
                "-",
                "-",
                "-",
                "-",
            )
            continue

        table.add_row(
            summary.task_id,
            summary.title,
            _task_status(summary.status),
            summary.repository_root,
            _moment(summary.created_at),
            str(summary.assignment_count),
            summary.last_event_type.value if summary.last_event_type else "-",
        )

    console.print(table)


def render_task_view(console: Console, view: TaskView) -> None:
    """Render ``flowmarshal task show``: contract first, then live state."""
    spec = view.spec
    console.print(f"[bold]{spec.id}[/]  {spec.title}   {_task_status(view.state.status)}")
    if spec.description:
        console.print(f"  {spec.description}")

    console.print()
    contract = Table(box=SIMPLE_HEAD, expand=False, pad_edge=False, show_header=False)
    contract.add_column("Field", style="bold", no_wrap=True)
    contract.add_column("Value", overflow="fold")
    contract.add_row("Created", _moment(spec.created_at))
    contract.add_row("Repository", str(spec.repository.root))
    contract.add_row("Base branch", spec.repository.base_branch or "(detached HEAD)")
    contract.add_row("Base commit", spec.repository.base_commit or "(no commits yet)")
    contract.add_row("Events", str(len(view.events)))
    console.print(contract)

    if spec.acceptance_criteria:
        console.print("\n[bold]Acceptance criteria[/]")
        for item in spec.acceptance_criteria:
            console.print(f"  - {item}")

    if spec.constraints:
        console.print("\n[bold]Constraints[/]")
        for item in spec.constraints:
            console.print(f"  - {item}")

    _render_assignments(console, view)
    _render_latest_checkpoint(console, view)

    console.print("\n[bold]Recent events[/]")
    render_events(console, view.recent_events)

    console.print("\n[bold]Paths[/]")
    console.print(f"  task     {view.paths.task_file}")
    console.print(f"  state    {view.paths.state_file}")
    console.print(f"  events   {view.paths.events_file}")
    console.print(f"  storage  {view.paths.root}")

    _warn_if_stale(console, view)


def render_status(console: Console, view: TaskView) -> None:
    """Render ``flowmarshal status``: the operational view, no contract."""
    console.print(f"[bold]{view.spec.id}[/]  {view.spec.title}   {_task_status(view.state.status)}")
    _render_assignments(console, view)
    _render_checkpoints(console, view)

    last = view.events[-1] if view.events else None
    if last is not None:
        console.print(
            f"\n[bold]Last event[/]  #{last.sequence} {last.event_type.value} "
            f"at {_moment(last.occurred_at)}"
        )

    _warn_if_stale(console, view)


def _render_assignments(console: Console, view: TaskView) -> None:
    """Render the assignment table.

    Column count is kept low deliberately: these tables are read in an 80-column
    PowerShell window, and a sixth column makes Rich wrap identifiers one
    character per line. Handoff lineage goes underneath as prose instead, where
    it is both readable and complete.
    """
    console.print("\n[bold]Assignments[/]")
    if not view.state.assignments:
        console.print("  [dim]none yet[/]")
        return

    table = Table(box=SIMPLE_HEAD, expand=False, pad_edge=False)
    table.add_column("Assignment", style="bold", no_wrap=True)
    table.add_column("Agent", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("Execution", no_wrap=True)
    table.add_column("Updated", no_wrap=True, overflow="ellipsis")

    for assignment in view.state.assignments:
        table.add_row(
            assignment.assignment_id,
            assignment.agent_id,
            _assignment_status(assignment.status),
            assignment.execution_id or "-",
            _moment(assignment.updated_at),
        )

    console.print(table)

    for assignment in view.state.assignments:
        if assignment.predecessor_assignment_id is None:
            continue
        reason = f' - "{assignment.handoff_reason}"' if assignment.handoff_reason else ""
        console.print(
            f"  [dim]{assignment.assignment_id} continues {assignment.predecessor_assignment_id} "
            f"({assignment.predecessor_agent_id}) from checkpoint "
            f"{assignment.source_checkpoint_id}{reason}[/]"
        )


def _render_checkpoints(console: Console, view: TaskView) -> None:
    console.print("\n[bold]Checkpoints[/]")
    if not view.state.checkpoints:
        console.print("  [dim]none yet[/]")
        return

    table = Table(box=SIMPLE_HEAD, expand=False, pad_edge=False)
    table.add_column("Checkpoint", style="bold", no_wrap=True)
    table.add_column("Assignment", no_wrap=True)
    table.add_column("Branch", no_wrap=True, overflow="ellipsis")
    table.add_column("HEAD", no_wrap=True)
    table.add_column("Tree", no_wrap=True)
    table.add_column("Created", no_wrap=True, overflow="ellipsis")

    for reference in view.state.checkpoints:
        table.add_row(
            reference.checkpoint_id,
            reference.assignment_id,
            reference.branch or "(detached)",
            (reference.head_commit or "-")[:8],
            "[yellow]dirty[/]" if reference.is_dirty else "[green]clean[/]",
            _moment(reference.created_at),
        )

    console.print(table)


def _render_latest_checkpoint(console: Console, view: TaskView) -> None:
    manifest = view.latest_checkpoint
    if manifest is None:
        console.print("\n[bold]Latest checkpoint[/]")
        console.print("  [dim]none yet[/]")
        return

    git = manifest.git
    console.print(f"\n[bold]Latest checkpoint[/]  {manifest.checkpoint_id}")
    console.print(f"  assignment   {manifest.assignment_id} ({manifest.agent_id})")
    console.print(f"  branch       {git.branch or '(detached HEAD)'}")
    console.print(f"  head         {git.head_commit or '(no commits yet)'}")
    console.print(
        f"  files        {len(git.staged_files)} staged, "
        f"{len(git.modified_files)} modified, {len(git.untracked_files)} untracked"
    )
    console.print(
        f"  patches      working {git.working_patch_bytes} B, staged {git.staged_patch_bytes} B"
    )
    if manifest.contribution.summary:
        console.print(f"  agent said   {manifest.contribution.summary}")


def render_events(console: Console, events: Sequence[TaskEvent]) -> None:
    """Render events as structured entries, never as raw log lines.

    Two lines per event rather than a table: the detail of a handoff or a
    checkpoint does not fit in a fifth column of an 80-column window, and
    forcing it there wraps identifiers one character at a time.
    """
    if not events:
        console.print("  [dim]no events match[/]")
        return

    for event in events:
        console.print(
            f"[bold]#{event.sequence:<4}[/]{_moment(event.occurred_at)}  "
            f"[cyan]{event.event_type.value:<20}[/]"
            f"[dim]{event.actor.type.value}:{event.actor.id}[/]"
        )
        console.print(f"      {_summarise_event(event)}")


def _summarise_event(event: TaskEvent) -> str:
    """One line describing what an event actually did.

    Dispatches on the event class rather than on payload attributes, so adding
    an event type is a type error here until it is rendered.
    """
    if isinstance(event, TaskCreatedEvent):
        return event.payload.title

    if isinstance(event, TaskStatusChangedEvent):
        reason = f" - {event.payload.reason}" if event.payload.reason else ""
        return f"{event.payload.previous.value} -> {event.payload.current.value}{reason}"

    if isinstance(event, AssignmentCreatedEvent):
        declared = event.payload
        origin = (
            f", continuing {declared.predecessor_assignment_id}"
            if declared.predecessor_assignment_id
            else ""
        )
        return f"{declared.assignment_id} assigned to {declared.agent_id}{origin}"

    if isinstance(event, AssignmentStartedEvent):
        started = event.payload
        where = f" in {started.workspace_id}" if started.workspace_id else ""
        return (
            f"{started.assignment_id} on {started.agent_id} "
            f"(execution {started.execution_id}){where}"
        )

    if isinstance(event, AssignmentCompletedEvent):
        finished = event.payload
        evidence = f", checkpoint {finished.checkpoint_id}" if finished.checkpoint_id else ""
        return f"{finished.assignment_id} ({finished.agent_id}): {finished.summary}{evidence}"

    if isinstance(event, PlanProposedEvent):
        proposed = event.payload
        return (
            f"{proposed.plan_id} revision {proposed.revision} by {proposed.coordinator_agent} "
            f"({proposed.source}), {proposed.assignment_count} assignment(s)"
        )

    if isinstance(event, PlanRevisedEvent):
        revised = event.payload
        why = f' - "{revised.reason}"' if revised.reason else ""
        return (
            f"{revised.plan_id} revision {revised.previous_revision} -> {revised.revision} "
            f"({revised.source}){why}"
        )

    if isinstance(event, PlanApprovedEvent):
        approved = event.payload
        return (
            f"{approved.plan_id} revision {approved.revision} approved, "
            f"{len(approved.assignments)} assignment(s) created"
        )

    if isinstance(event, PlanRejectedEvent):
        rejected = event.payload
        return f'{rejected.plan_id} rejected at revision {rejected.revision} - "{rejected.reason}"'

    if isinstance(event, AgentExecutionStartedEvent):
        launched = event.payload
        resumed = f", resuming {launched.resumed_session_id}" if launched.resumed_session_id else ""
        where = f" in {launched.workspace_id}" if launched.workspace_id else ""
        return (
            f"{launched.execution_id} on {launched.agent_id} for "
            f"{launched.assignment_id}{where} ({launched.invocation_profile}){resumed}"
        )

    if isinstance(event, AgentExecutionFinishedEvent):
        ended = event.payload
        exit_code = f", exit {ended.exit_code}" if ended.exit_code is not None else ""
        scope = f", {ended.scope_violations} scope violation(s)" if ended.scope_violations else ""
        return (
            f"{ended.execution_id} {ended.status} ({ended.outcome}) after "
            f"{ended.duration_seconds:.1f}s{exit_code}{scope}"
        )

    if isinstance(event, AgentExecutionBlockedEvent):
        blocked = event.payload
        return f"{blocked.execution_id} blocked: {blocked.outcome} - {blocked.detail}"

    if isinstance(event, WorkspacePreparedEvent):
        prepared = event.payload
        owner = prepared.assignment_id or prepared.kind.value.lower()
        return (
            f"{prepared.workspace_id} for {owner} on {prepared.branch_name} "
            f"from {prepared.base_commit[:8]}"
        )

    if isinstance(event, WorkspaceRemovedEvent):
        gone = event.payload
        branch = "branch deleted" if gone.branch_deleted else f"branch {gone.branch_name} kept"
        forced = ", forced" if gone.forced else ""
        reason = f' - "{gone.reason}"' if gone.reason else ""
        return f"{gone.workspace_id} removed, {branch}{forced}{reason}"

    if isinstance(event, CheckpointCreatedEvent):
        created = event.payload
        tree = "dirty" if created.is_dirty else "clean"
        return (
            f"{created.checkpoint_id} for {created.assignment_id} ({created.agent_id}), "
            f"{created.changed_files} changed file(s), {tree}"
        )

    handoff = event.payload
    reason = f' - "{handoff.reason}"' if handoff.reason else ""
    return (
        f"{handoff.source_assignment_id} ({handoff.source_agent_id}) -> "
        f"{handoff.target_assignment_id} ({handoff.target_agent_id}) "
        f"via {handoff.checkpoint_id}{reason}"
    )


def render_started_assignment(console: Console, started: StartedAssignment) -> None:
    """Confirm a started assignment."""
    assignment = started.assignment
    console.print(
        f"[bold green]Started[/] assignment [bold]{assignment.assignment_id}[/] "
        f"on agent [bold]{assignment.agent_id}[/]"
    )
    console.print(f"  execution   {assignment.execution_id}")
    console.print(f"  assignment  {_assignment_status(assignment.status)}")
    console.print(f"  task        {_task_status(started.state.status)}")
    console.print(f"  briefing    {started.briefing_path}")


def render_checkpoint(console: Console, captured: CapturedCheckpoint) -> None:
    """Confirm a captured checkpoint."""
    manifest = captured.checkpoint.manifest
    git = manifest.git
    console.print(f"[bold green]Checkpoint[/] [bold]{manifest.checkpoint_id}[/]")
    console.print(f"  assignment  {manifest.assignment_id} ({manifest.agent_id})")
    console.print(f"  branch      {git.branch or '(detached HEAD)'}")
    console.print(f"  head        {git.head_commit or '(no commits yet)'}")
    console.print(
        f"  files       {len(git.staged_files)} staged, {len(git.modified_files)} modified, "
        f"{len(git.untracked_files)} untracked"
    )
    console.print(f"  directory   {captured.checkpoint.directory}")
    if manifest.working_patch:
        console.print(f"  working     {captured.checkpoint.directory / manifest.working_patch}")
    if manifest.staged_patch:
        console.print(f"  staged      {captured.checkpoint.directory / manifest.staged_patch}")
    if git.untracked_files:
        console.print(
            "\n[dim]Untracked file contents are not captured. Continue in the same "
            "workspace, or recreate them.[/]"
        )


def render_handoff(console: Console, result: HandoffResult) -> None:
    """Confirm a handoff, showing both sides."""
    console.print(
        f"[bold green]Handed off[/] on task [bold]{result.task_id}[/] "
        f"via checkpoint [bold]{result.checkpoint.checkpoint_id}[/]"
    )

    table = Table(box=SIMPLE_HEAD, expand=False, pad_edge=False)
    table.add_column("Side", style="bold", no_wrap=True)
    table.add_column("Assignment", no_wrap=True)
    table.add_column("Agent", no_wrap=True)
    table.add_column("Status", no_wrap=True)

    table.add_row(
        "from",
        result.source.assignment_id,
        result.source.agent_id,
        _assignment_status(result.source.status),
    )
    table.add_row(
        "to",
        result.target.assignment_id,
        result.target.agent_id,
        _assignment_status(result.target.status),
    )
    console.print(table)

    if result.reason:
        console.print(f"  reason      {result.reason}")
    console.print(f"  checkpoint  {result.checkpoint.directory}")
    console.print(
        f"\n[dim]The target assignment is READY. Start it with "
        f"'flowmarshal task start {result.task_id} --agent {result.target.agent_id}' "
        f"when phase 5 lands automatic resumption.[/]"
    )


def render_rebuild(console: Console, outcome: RebuildOutcome, *, check_only: bool) -> None:
    """Report what the rebuild found."""
    if outcome.cache_missing:
        console.print("[yellow]state.yaml was missing.[/]")
    elif outcome.matches:
        console.print("[bold green]state.yaml matches the event log.[/]")
    else:
        console.print(
            f"[yellow]state.yaml disagrees with the event log "
            f"({len(outcome.differences)} difference(s)):[/]"
        )
        for difference in outcome.differences:
            console.print(f"  - {difference}")

    console.print(
        f"  events      {outcome.projected.last_sequence}\n"
        f"  status      {outcome.projected.status.value}\n"
        f"  assignments {len(outcome.projected.assignments)}\n"
        f"  checkpoints {len(outcome.projected.checkpoints)}"
    )

    if check_only:
        console.print("\n[dim]--check: nothing was written.[/]")
    elif outcome.written:
        console.print("\n[bold green]state.yaml rebuilt.[/]")
    else:
        console.print("\n[dim]Nothing to do.[/]")


def _warn_if_stale(console: Console, view: TaskView) -> None:
    if not view.cache_is_stale:
        return
    console.print(
        f"\n[yellow]state.yaml is out of date[/] "
        f"({len(view.cache_differences)} difference(s)). The values above come from the "
        f"event log, which is authoritative. Run "
        f"'flowmarshal task rebuild-state {view.spec.id}' to refresh the cache."
    )
