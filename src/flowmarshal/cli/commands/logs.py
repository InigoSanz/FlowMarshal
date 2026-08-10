"""``flowmarshal logs``."""

from __future__ import annotations

import asyncio
from typing import Annotated

import typer
from rich.console import Console

from flowmarshal.application.queries import ReadEventsService
from flowmarshal.cli.context import AppContext, build_context, handled_errors
from flowmarshal.domain.events import EventType
from flowmarshal.ui.console import build_console
from flowmarshal.ui.task_tables import render_events

__all__ = ["logs"]


def logs(
    task_id: Annotated[str, typer.Argument(help="Task whose event log to read.")],
    limit: Annotated[
        int | None,
        typer.Option("--limit", "-n", help="Show only the most recent N events.", min=1),
    ] = None,
    event_type: Annotated[
        EventType | None,
        typer.Option("--event-type", help="Show only events of this type."),
    ] = None,
    agent: Annotated[
        str | None,
        typer.Option("--agent", help="Show only events concerning this agent."),
    ] = None,
    assignment: Annotated[
        str | None,
        typer.Option("--assignment", "-a", help="Read an assignment's agent output instead."),
    ] = None,
    execution: Annotated[
        str | None,
        typer.Option("--execution", "-e", help="Read one execution's agent output."),
    ] = None,
    stream: Annotated[
        str,
        typer.Option("--stream", help="Which stream to read: stdout, stderr or events."),
    ] = "stdout",
) -> None:
    """Read a task's history, or one execution's raw output.

    Two different things, deliberately kept apart. Without ``--assignment`` or
    ``--execution`` this reads the task's canonical event log: lifecycle, not
    transcripts. With one of them it reads what an agent actually printed, from
    that execution's own log files.

    ``--follow`` is still absent: attaching to a live agent is phase 6.
    """
    console = build_console()

    if assignment or execution:
        _render_agent_output(
            console,
            task_id,
            assignment_id=assignment,
            execution_id=execution,
            stream=stream,
            limit=limit,
        )
        return

    with handled_errors(console):
        context = build_context()
        events = asyncio.run(
            ReadEventsService(context.services).execute(
                task_id,
                limit=limit,
                event_type=event_type,
                agent_id=agent,
            )
        )

    render_events(console, events)


def _render_agent_output(
    console: Console,
    task_id: str,
    *,
    assignment_id: str | None,
    execution_id: str | None,
    stream: str,
    limit: int | None,
) -> None:
    """Print the tail of one execution's stream."""
    if stream not in {"stdout", "stderr", "events"}:
        console.print(
            f"[bold red]Error:[/] --stream expects stdout, stderr or events, got {stream!r}."
        )
        raise typer.Exit(2)

    with handled_errors(console):
        context = build_context()
        resolved = execution_id or asyncio.run(_latest_execution(context, task_id, assignment_id))
        if resolved is None:
            console.print(
                f"[dim]No execution has been recorded for {assignment_id or 'this task'} yet.[/]"
            )
            return

        lines = asyncio.run(context.executions.read_stream(task_id, resolved, stream, limit=limit))

    console.print(f"[bold]{resolved}[/] · {stream}")
    for line in lines:
        console.print(f"  {line}")
    if not lines:
        console.print("  [dim](empty)[/]")


async def _latest_execution(
    context: AppContext, task_id: str, assignment_id: str | None
) -> str | None:
    """Most recent execution of an assignment, or of the task."""
    state = await context.services.project(task_id)
    candidates = state.executions_of(assignment_id) if assignment_id else tuple(state.executions)
    return candidates[-1].execution_id if candidates else None
