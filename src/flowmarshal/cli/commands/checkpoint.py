"""``flowmarshal checkpoint``."""

from __future__ import annotations

import asyncio
from typing import Annotated

import typer

from flowmarshal.application.create_checkpoint import CreateCheckpointService
from flowmarshal.cli.context import build_context, handled_errors
from flowmarshal.ui.console import build_console
from flowmarshal.ui.task_tables import render_checkpoint

__all__ = ["checkpoint_app"]

checkpoint_app = typer.Typer(
    name="checkpoint",
    help="Capture verifiable evidence of an assignment's progress.",
    no_args_is_help=True,
)


@checkpoint_app.command("create")
def create(
    task_id: Annotated[str, typer.Argument(help="Task the assignment belongs to.")],
    assignment: Annotated[
        str,
        typer.Option("--assignment", "-a", help="Assignment to checkpoint, e.g. ASG-A1B2C3D4."),
    ],
) -> None:
    """Capture a checkpoint: what the agent claims, plus what Git shows.

    The manifest and its patches are written first; the event is recorded only
    once they are safely on disk.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        captured = asyncio.run(
            CreateCheckpointService(context.services).execute(task_id, assignment)
        )

    render_checkpoint(console, captured)
