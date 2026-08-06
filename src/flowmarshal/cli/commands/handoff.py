"""``flowmarshal handoff``."""

from __future__ import annotations

import asyncio
from typing import Annotated

import typer

from flowmarshal.application.handoff import HandoffService
from flowmarshal.cli.context import build_context, handled_errors
from flowmarshal.ui.console import build_console
from flowmarshal.ui.task_tables import render_handoff

__all__ = ["handoff"]


def handoff(
    task_id: Annotated[str, typer.Argument(help="Task the assignment belongs to.")],
    from_assignment: Annotated[
        str,
        typer.Option("--from-assignment", help="Assignment being relieved."),
    ],
    to_agent: Annotated[
        str,
        typer.Option("--to-agent", help="Agent taking over. Must be a different one."),
    ],
    reason: Annotated[
        str | None,
        typer.Option("--reason", help="Why the work is being transferred."),
    ] = None,
) -> None:
    """Transfer an assignment to another agent.

    Captures a checkpoint, then records the transfer as a single event so the
    projection can never show a source handed off to a target that does not
    exist. The source ends ``HANDED_OFF`` and the target starts ``READY``:
    a transferred assignment is not a completed one.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        result = asyncio.run(
            HandoffService(context.services).execute(
                task_id,
                source_assignment_id=from_assignment,
                target_agent_id=to_agent,
                reason=reason,
            )
        )

    render_handoff(console, result)
