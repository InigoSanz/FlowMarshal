"""``flowmarshal status``."""

from __future__ import annotations

import asyncio
from typing import Annotated

import typer

from flowmarshal.application.queries import ShowTaskService
from flowmarshal.cli.context import build_context, handled_errors
from flowmarshal.ui.console import build_console
from flowmarshal.ui.task_tables import render_status

__all__ = ["status"]


def status(
    task_id: Annotated[str, typer.Argument(help="Task to report on.")],
) -> None:
    """Show the live state of a task: assignments, agents and checkpoints.

    The task id is required on purpose. An implicit "current task" would be
    ambient state that is easy to get wrong and hard to notice.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        view = asyncio.run(ShowTaskService(context.services).execute(task_id))

    render_status(console, view)
