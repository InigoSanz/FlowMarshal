"""``flowmarshal execution``: inspect and reconcile agent runs."""

from __future__ import annotations

import asyncio
from typing import Annotated

import typer

from flowmarshal.application.execution_queries import (
    ExecutionReconciler,
    ListExecutionsService,
    ReconcileExecutionsReport,
    ShowExecutionService,
)
from flowmarshal.cli.context import AppContext, build_context, handled_errors
from flowmarshal.ui.console import build_console
from flowmarshal.ui.execution_tables import (
    render_execution_detail,
    render_execution_list,
    render_reconcile_report,
)

__all__ = ["execution_app"]

execution_app = typer.Typer(
    name="execution",
    help="Inspect the processes FlowMarshal launched, and recover from the ones that died.",
    no_args_is_help=True,
)


@execution_app.command("list")
def list_executions(
    task_id: Annotated[str, typer.Argument(help="Task whose executions to list.")],
    assignment: Annotated[
        str | None,
        typer.Option("--assignment", "-a", help="Only executions of this assignment."),
    ] = None,
) -> None:
    """List every process launched against a task, oldest first.

    An assignment can have several: another turn, a retry after a quota, a new
    agent after a handoff. Read-only, so it works while a run is in progress.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        views = asyncio.run(
            ListExecutionsService(context.services, context.executions).execute(
                task_id, assignment_id=assignment
            )
        )

    render_execution_list(console, views)


@execution_app.command("show")
def show(
    task_id: Annotated[str, typer.Argument(help="Task the execution belongs to.")],
    execution: Annotated[
        str, typer.Option("--execution", "-e", help="Execution id, e.g. EXEC-A1B2C3D4.")
    ],
    tail: Annotated[int, typer.Option("--tail", help="Lines of each stream to show.", min=0)] = 20,
) -> None:
    """Show one execution: how it was invoked, how it ended, and its last output."""
    console = build_console()

    with handled_errors(console):
        context = build_context()
        detail = asyncio.run(
            ShowExecutionService(context.services, context.executions).execute(
                task_id, execution, tail=tail
            )
        )

    render_execution_detail(console, detail)


@execution_app.command("reconcile")
def reconcile(
    task_id: Annotated[str, typer.Argument(help="Task to reconcile.")],
    check: Annotated[
        bool,
        typer.Option("--check", help="Report without changing anything. Exits 1 on drift."),
    ] = False,
    repair: Annotated[
        bool,
        typer.Option("--repair", help="Close executions whose process is gone."),
    ] = False,
) -> None:
    """Compare executions the log calls running against the operating system.

    ``--repair`` closes only those whose process provably no longer exists, and
    records them as interrupted. It never signals a process, never deletes a
    file and never decides that abandoned work succeeded.
    """
    console = build_console()

    if check and repair:
        console.print("[bold red]Error:[/] --check and --repair are mutually exclusive.")
        raise typer.Exit(2)

    with handled_errors(console):
        context = build_context()
        if repair:
            report = asyncio.run(_repair_with_lease(context, task_id))
        else:
            report = asyncio.run(ExecutionReconciler(context.services).execute(task_id))

    render_reconcile_report(console, report, repair=repair)

    if check and not report.is_consistent:
        raise typer.Exit(1)


async def _repair_with_lease(context: AppContext, task_id: str) -> ReconcileExecutionsReport:
    """Repairing mutates the log, so it takes the writer lease."""
    async with context.leases.hold(task_id, command=f"flowmarshal execution reconcile {task_id}"):
        return await ExecutionReconciler(context.services).execute(task_id, repair=True)
