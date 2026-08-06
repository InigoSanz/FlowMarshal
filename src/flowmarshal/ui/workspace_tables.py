"""Rich renderings for the workspace commands."""

from __future__ import annotations

from collections.abc import Sequence

from rich.box import SIMPLE_HEAD
from rich.console import Console
from rich.table import Table

from flowmarshal.application.prepare_workspace import PreparedWorkspace
from flowmarshal.application.reconcile_workspaces import ReconcileReport
from flowmarshal.application.remove_workspace import RemovedWorkspace
from flowmarshal.application.start_assignment import StartedAssignment
from flowmarshal.application.workspace_queries import WorkspaceDetail, WorkspaceView
from flowmarshal.domain.assignments import Assignment
from flowmarshal.domain.workspaces import WorkspaceStatus

__all__ = [
    "render_assignment_created",
    "render_prepared_workspace",
    "render_reconcile_report",
    "render_removed_workspace",
    "render_started_in_workspace",
    "render_workspace_detail",
    "render_workspace_list",
]

_STATUS_STYLES: dict[WorkspaceStatus, str] = {
    WorkspaceStatus.PREPARING: "cyan",
    WorkspaceStatus.READY: "bold green",
    WorkspaceStatus.DIRTY: "yellow",
    WorkspaceStatus.MISSING: "bold red",
    WorkspaceStatus.ORPHANED: "magenta",
    WorkspaceStatus.REMOVED: "dim",
    WorkspaceStatus.ERROR: "bold red",
}


def _status(status: WorkspaceStatus) -> str:
    return f"[{_STATUS_STYLES[status]}]{status.value}[/]"


def render_assignment_created(console: Console, assignment: Assignment) -> None:
    """Confirm a declared assignment."""
    console.print(
        f"[bold green]Assigned[/] [bold]{assignment.assignment_id}[/] "
        f"to agent [bold]{assignment.agent_id}[/]"
    )
    console.print(f"  status      {assignment.status.value}")
    console.print(
        f"\n[dim]Next: flowmarshal workspace prepare {assignment.task_id} "
        f"--assignment {assignment.assignment_id}[/]"
    )


def render_prepared_workspace(console: Console, prepared: PreparedWorkspace) -> None:
    """Confirm a created worktree."""
    workspace = prepared.workspace
    console.print(f"[bold green]Prepared[/] workspace [bold]{workspace.id}[/]")
    console.print(f"  kind        {workspace.kind.value}")
    console.print(f"  branch      {workspace.branch_name}")
    console.print(f"  path        {workspace.worktree_path}")
    console.print(f"  base commit {workspace.base_commit[:12]}")
    if prepared.assignment is not None:
        console.print(
            f"  assignment  {prepared.assignment.assignment_id} "
            f"({prepared.assignment.status.value})"
        )
        console.print(
            f"\n[dim]Next: flowmarshal task start {workspace.task_id} "
            f"--assignment {prepared.assignment.assignment_id}[/]"
        )
    else:
        console.print("\n[dim]Integration workspace. No branches are merged into it yet.[/]")


def render_started_in_workspace(console: Console, started: StartedAssignment) -> None:
    """Confirm an assignment started inside its worktree."""
    assignment = started.assignment
    console.print(
        f"[bold green]Started[/] assignment [bold]{assignment.assignment_id}[/] "
        f"on agent [bold]{assignment.agent_id}[/]"
    )
    console.print(f"  execution   {assignment.execution_id}")
    console.print(f"  assignment  {assignment.status.value}")
    console.print(f"  task        {started.state.status.value}")
    if started.workspace is not None:
        console.print(f"  workspace   {started.workspace.id}")
        console.print(f"  branch      {started.workspace.branch_name}")
        console.print(f"  working in  {started.workspace.worktree_path}")
    else:
        console.print(f"  working in  {started.workspace_path}  [dim](no workspace)[/]")
    console.print(f"  briefing    {started.briefing_path}")


def render_workspace_list(console: Console, views: Sequence[WorkspaceView]) -> None:
    """Render ``flowmarshal workspace list``.

    ``Recorded`` is what the event log says; ``Git`` is what the repository
    actually shows. They should agree, and when they do not, that is the point
    of the table.
    """
    if not views:
        console.print(
            "[dim]No workspaces yet. Prepare one with 'flowmarshal workspace prepare'.[/]"
        )
        return

    table = Table(box=SIMPLE_HEAD, expand=False, pad_edge=False)
    table.add_column("Workspace", style="bold", no_wrap=True)
    table.add_column("Kind", no_wrap=True)
    table.add_column("Assignment", no_wrap=True)
    table.add_column("Agent", no_wrap=True)
    table.add_column("Recorded", no_wrap=True)
    table.add_column("Git", no_wrap=True)
    table.add_column("HEAD", no_wrap=True)

    for view in views:
        workspace = view.workspace
        table.add_row(
            workspace.id,
            workspace.kind.value[:11],
            workspace.active_assignment_id or "-",
            view.active_agent_id or "-",
            _status(workspace.status),
            _status(view.observed_status),
            (view.git.head or "-")[:8] if view.git else "-",
        )

    console.print(table)

    for view in views:
        console.print(
            f"  [dim]{view.workspace.id}  {view.workspace.branch_name}  "
            f"{view.workspace.worktree_path}[/]"
        )
        if not view.branch_matches and view.git is not None:
            console.print(
                f"  [yellow]{view.workspace.id} is on branch "
                f"{view.git.branch or '(detached)'}, not {view.workspace.branch_name}[/]"
            )


def render_workspace_detail(console: Console, detail: WorkspaceDetail) -> None:
    """Render ``flowmarshal workspace show``."""
    view = detail.view
    workspace = view.workspace

    console.print(f"[bold]{workspace.id}[/]   {_status(view.observed_status)}")

    table = Table(box=SIMPLE_HEAD, expand=False, pad_edge=False, show_header=False)
    table.add_column("Field", style="bold", no_wrap=True)
    table.add_column("Value", overflow="fold")
    table.add_row("Kind", workspace.kind.value)
    table.add_row("Task", workspace.task_id)
    table.add_row("Repository", str(workspace.repository_root))
    table.add_row("Worktree", str(workspace.worktree_path))
    table.add_row("Branch", workspace.branch_name)
    table.add_row("Base commit", workspace.base_commit)
    table.add_row("HEAD", (view.git.head if view.git else None) or "(git does not report one)")
    table.add_row("Recorded status", workspace.status.value)
    table.add_row("Working tree", "dirty" if view.is_dirty else "clean")
    table.add_row("Created", workspace.created_at.strftime("%Y-%m-%d %H:%M:%SZ"))
    console.print(table)

    console.print("\n[bold]Assignments on this line of work[/]")
    if not detail.assignments:
        console.print("  [dim]none[/]")
    for assignment in detail.assignments:
        marker = (
            " [green](active)[/]"
            if assignment.assignment_id == (workspace.active_assignment_id)
            else ""
        )
        console.print(
            f"  {assignment.assignment_id}  {assignment.agent_id:<12} "
            f"{assignment.status.value}{marker}"
        )

    console.print("\n[bold]Checkpoints[/]")
    if not detail.checkpoints:
        console.print("  [dim]none[/]")
    for checkpoint in detail.checkpoints:
        console.print(
            f"  {checkpoint.checkpoint_id}  {checkpoint.assignment_id}  "
            f"{'dirty' if checkpoint.is_dirty else 'clean'}"
        )

    console.print("\n[bold]Changed files[/]")
    if not detail.changes:
        console.print("  [dim]working tree clean[/]")
    for change in detail.changes[:20]:
        console.print(f"  {change.index_status}{change.worktree_status}  {change.path}")
    if len(detail.changes) > 20:
        console.print(f"  [dim]... and {len(detail.changes) - 20} more[/]")

    if detail.divergences:
        console.print("\n[yellow]Divergences[/]")
        for item in detail.divergences:
            console.print(f"  - {item}")


def render_removed_workspace(console: Console, removed: RemovedWorkspace) -> None:
    """Confirm a retired worktree."""
    console.print(f"[bold green]Removed[/] workspace [bold]{removed.workspace.id}[/]")
    console.print(f"  path        {removed.workspace.worktree_path}")
    console.print(f"  branch      {removed.branch_name}")

    if removed.branch_deleted:
        console.print("  branch      [yellow]deleted[/]")
    else:
        reason = removed.branch_kept_reason or "branches are kept unless --delete-branch is given"
        console.print(f"  [dim]branch kept: {reason}[/]")

    if removed.forced and removed.pending_changes:
        console.print(
            f"  [yellow]--force discarded {removed.pending_changes} uncommitted change(s)[/]"
        )
    console.print("\n[dim]History and checkpoints are kept.[/]")


def render_reconcile_report(console: Console, report: ReconcileReport, *, repair: bool) -> None:
    """Render ``flowmarshal workspace reconcile``."""
    console.print(
        f"[bold]{report.task_id}[/]  {report.checked_workspaces} workspace(s), "
        f"{report.git_worktrees} git worktree(s)"
    )

    if report.is_consistent:
        console.print("\n[bold green]The event log, the metadata and git agree.[/]")
    else:
        console.print(f"\n[yellow]{len(report.divergences)} divergence(s):[/]")
        table = Table(box=SIMPLE_HEAD, expand=False, pad_edge=False)
        table.add_column("Kind", style="bold", no_wrap=True)
        table.add_column("Workspace", no_wrap=True)
        table.add_column("Fix", no_wrap=True)
        table.add_column("Detail", overflow="fold")
        for divergence in report.divergences:
            table.add_row(
                divergence.kind.value,
                divergence.workspace_id or "-",
                "[green]--repair[/]" if divergence.repairable else "[yellow]manual[/]",
                divergence.detail,
            )
        console.print(table)

    if repair and report.repaired:
        console.print("\n[bold green]Repaired[/]")
        for item in report.repaired:
            console.print(f"  - {item}")

    for note in report.notes:
        console.print(f"\n[dim]{note}[/]")

    if not repair and report.divergences:
        console.print(
            f"\n[dim]--check made no changes. "
            f"'flowmarshal workspace reconcile {report.task_id} --repair' applies only the "
            f"non-destructive fixes.[/]"
        )
