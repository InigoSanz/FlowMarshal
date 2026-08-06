"""``flowmarshal logs``."""

from __future__ import annotations

import asyncio
from typing import Annotated

import typer

from flowmarshal.application.queries import ReadEventsService
from flowmarshal.cli.context import build_context, handled_errors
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
) -> None:
    """Read a task's canonical event log.

    Events are parsed and rendered as structured rows, not printed as raw lines:
    ``events.jsonl`` is a history, not a text log.

    ``--follow`` is deliberately absent until phase 5, when there is a running
    agent producing events worth watching.
    """
    console = build_console()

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
