"""``flowmarshal workspace``."""

from __future__ import annotations

import asyncio
from typing import Annotated

import typer

from flowmarshal.application.prepare_workspace import PrepareWorkspaceService
from flowmarshal.application.reconcile_workspaces import ReconcileWorkspacesService
from flowmarshal.application.remove_workspace import RemoveWorkspaceService
from flowmarshal.application.workspace_queries import ListWorkspacesService, ShowWorkspaceService
from flowmarshal.cli.context import build_context, handled_errors
from flowmarshal.domain.workspaces import WorkspaceKind
from flowmarshal.ui.console import build_console
from flowmarshal.ui.workspace_tables import (
    render_prepared_workspace,
    render_reconcile_report,
    render_removed_workspace,
    render_workspace_detail,
    render_workspace_list,
)

__all__ = ["workspace_app"]

workspace_app = typer.Typer(
    name="workspace",
    help="Create, inspect and retire the isolated Git worktrees agents work in.",
    no_args_is_help=True,
)


@workspace_app.command("prepare")
def prepare(
    task_id: Annotated[str, typer.Argument(help="Task the assignment belongs to.")],
    assignment: Annotated[
        str,
        typer.Option("--assignment", "-a", help="Assignment to give a workspace to."),
    ],
) -> None:
    """Create an isolated branch and worktree for an assignment.

    The worktree starts from the commit the task recorded, not from wherever
    the base branch points now, so it stays reproducible as the repository
    moves on. The main checkout is never modified.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        prepared = asyncio.run(
            PrepareWorkspaceService(context.services, paths=context.workspace_paths).execute(
                task_id, assignment_id=assignment
            )
        )

    render_prepared_workspace(console, prepared)


@workspace_app.command("prepare-integration")
def prepare_integration(
    task_id: Annotated[str, typer.Argument(help="Task to prepare an integration branch for.")],
) -> None:
    """Create the integration workspace of a task.

    Nothing is merged into it: this only sets up the branch and worktree where
    agent branches will be combined in phase 7. At most one per task.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        prepared = asyncio.run(
            PrepareWorkspaceService(context.services, paths=context.workspace_paths).execute(
                task_id, kind=WorkspaceKind.INTEGRATION
            )
        )

    render_prepared_workspace(console, prepared)


@workspace_app.command("list")
def list_workspaces(
    task_id: Annotated[str, typer.Argument(help="Task whose workspaces to list.")],
    all_workspaces: Annotated[
        bool,
        typer.Option("--all", help="Include workspaces that have been removed."),
    ] = False,
) -> None:
    """List the workspaces of a task, recorded state next to real Git state."""
    console = build_console()

    with handled_errors(console):
        context = build_context()
        views = asyncio.run(
            ListWorkspacesService(context.services, paths=context.workspace_paths).execute(
                task_id, include_removed=all_workspaces
            )
        )

    render_workspace_list(console, views)


@workspace_app.command("show")
def show(
    task_id: Annotated[str, typer.Argument(help="Task the workspace belongs to.")],
    workspace: Annotated[
        str,
        typer.Option("--workspace", "-w", help="Workspace to inspect, e.g. WS-A1B2C3D4."),
    ],
) -> None:
    """Show one workspace: metadata, assignments, checkpoints and Git state."""
    console = build_console()

    with handled_errors(console):
        context = build_context()
        detail = asyncio.run(
            ShowWorkspaceService(context.services, paths=context.workspace_paths).execute(
                task_id, workspace
            )
        )

    render_workspace_detail(console, detail)


@workspace_app.command("remove")
def remove(
    task_id: Annotated[str, typer.Argument(help="Task the workspace belongs to.")],
    workspace: Annotated[
        str,
        typer.Option("--workspace", "-w", help="Workspace to retire."),
    ],
    force: Annotated[
        bool,
        typer.Option("--force", help="Remove even when it has uncommitted changes."),
    ] = False,
    delete_branch: Annotated[
        bool,
        typer.Option("--delete-branch", help="Also delete the branch, if it is safe to."),
    ] = False,
    reason: Annotated[
        str | None,
        typer.Option("--reason", help="Why the workspace is being retired."),
    ] = None,
) -> None:
    """Retire a worktree.

    Conservative by default: a workspace with uncommitted work is refused, the
    branch is kept, and the removal goes through ``git worktree remove`` rather
    than deleting the directory. History and checkpoints are always kept.

    ``--force`` accepts the loss of uncommitted changes. ``--delete-branch`` is
    separate and still refuses protected branches, the task's base branch, and
    any branch another worktree is using.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        removed = asyncio.run(
            RemoveWorkspaceService(context.services, paths=context.workspace_paths).execute(
                task_id,
                workspace,
                force=force,
                delete_branch=delete_branch,
                reason=reason,
            )
        )

    render_removed_workspace(console, removed)


@workspace_app.command("reconcile")
def reconcile(
    task_id: Annotated[str, typer.Argument(help="Task to reconcile.")],
    check: Annotated[
        bool,
        typer.Option("--check", help="Report divergences without changing anything. Exits 1."),
    ] = False,
    repair: Annotated[
        bool,
        typer.Option("--repair", help="Apply the non-destructive fixes."),
    ] = False,
) -> None:
    """Compare the event log, the workspace metadata and ``git worktree list``.

    ``--repair`` only refreshes stale metadata and marks a workspace as missing.
    It never deletes a directory or a branch, never discards changes, and never
    guesses between two candidate workspaces.
    """
    console = build_console()

    if check and repair:
        console.print("[bold red]Error:[/] --check and --repair are mutually exclusive.")
        raise typer.Exit(2)

    with handled_errors(console):
        context = build_context()
        report = asyncio.run(
            ReconcileWorkspacesService(context.services, paths=context.workspace_paths).execute(
                task_id, repair=repair
            )
        )

    render_reconcile_report(console, report, repair=repair)

    # A drifted state is a script-visible failure, which is what --check is for.
    if not report.is_consistent and not repair:
        raise typer.Exit(1)
