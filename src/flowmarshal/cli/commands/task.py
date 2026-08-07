"""``flowmarshal task``."""

from __future__ import annotations

import asyncio
from typing import Annotated

import typer

from flowmarshal.application.complete_assignment import CompleteAssignmentService
from flowmarshal.application.create_assignment import CreateAssignmentService
from flowmarshal.application.create_task import CreateTaskService, NewTaskRequest
from flowmarshal.application.plan_queries import ListAssignmentsService
from flowmarshal.application.queries import ListTasksService, ShowTaskService
from flowmarshal.application.rebuild_state import RebuildTaskStateService
from flowmarshal.application.start_assignment import StartAssignmentService
from flowmarshal.cli.context import build_context, handled_errors
from flowmarshal.ui.console import build_console
from flowmarshal.ui.plan_tables import render_assignments, render_completed_assignment
from flowmarshal.ui.task_tables import (
    render_rebuild,
    render_task_created,
    render_task_list,
    render_task_view,
)
from flowmarshal.ui.workspace_tables import (
    render_assignment_created,
    render_started_in_workspace,
)

__all__ = ["task_app"]

task_app = typer.Typer(
    name="task",
    help="Create and inspect development tasks.",
    no_args_is_help=True,
)


@task_app.command("create")
def create(
    title: Annotated[str, typer.Argument(help="What the task is about.")],
    description: Annotated[
        str | None,
        typer.Option("--description", "-d", help="Longer explanation of the work."),
    ] = None,
    base_branch: Annotated[
        str | None,
        typer.Option("--base-branch", help="Branch the work starts from. Defaults to the current."),
    ] = None,
    acceptance: Annotated[
        list[str] | None,
        typer.Option("--acceptance", help="Acceptance criterion. Repeat for several."),
    ] = None,
    constraint: Annotated[
        list[str] | None,
        typer.Option("--constraint", help="Constraint the agents must respect. Repeat freely."),
    ] = None,
) -> None:
    """Create a task anchored to the current Git repository.

    Records the branch and commit the work starts from, so later checkpoints can
    say what actually changed.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        created = asyncio.run(
            CreateTaskService(context.services).execute(
                NewTaskRequest(
                    title=title,
                    cwd=context.cwd,
                    description=description,
                    base_branch=base_branch,
                    acceptance_criteria=tuple(acceptance or ()),
                    constraints=tuple(constraint or ()),
                )
            )
        )

    render_task_created(console, created)


@task_app.command("list")
def list_tasks() -> None:
    """List every stored task.

    A task that cannot be read is listed as an error rather than skipped.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        summaries = asyncio.run(ListTasksService(context.services).execute())

    render_task_list(console, summaries)


@task_app.command("show")
def show(
    task_id: Annotated[str, typer.Argument(help="Task id, e.g. FM-20260806-A1B2C3D4.")],
    events: Annotated[
        int,
        typer.Option("--events", help="How many recent events to display.", min=0),
    ] = 10,
) -> None:
    """Show a task's contract, projected state, assignments and recent events."""
    console = build_console()

    with handled_errors(console):
        context = build_context()
        view = asyncio.run(ShowTaskService(context.services).execute(task_id, tail=events))

    render_task_view(console, view)


@task_app.command("assign")
def assign(
    task_id: Annotated[str, typer.Argument(help="Task to add an assignment to.")],
    agent: Annotated[
        str,
        typer.Option("--agent", help="Agent to assign. Only 'fake' is executable in this phase."),
    ] = "fake",
) -> None:
    """Declare an assignment without starting anything.

    It lands in ``PENDING``: no worktree yet, no agent running. Prepare its
    workspace next, then start it. Splitting the steps is what lets several
    assignments be laid out before any agent moves.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        assignment = asyncio.run(CreateAssignmentService(context.services).execute(task_id, agent))

    render_assignment_created(console, assignment)


@task_app.command("start")
def start(
    task_id: Annotated[str, typer.Argument(help="Task to work on.")],
    agent: Annotated[
        str | None,
        typer.Option("--agent", help="Create, prepare and start in one step."),
    ] = None,
    assignment: Annotated[
        str | None,
        typer.Option("--assignment", "-a", help="Start an assignment whose workspace is ready."),
    ] = None,
) -> None:
    """Start an agent inside its isolated worktree.

    Two forms, and they may not be combined:

    * ``--assignment`` starts an existing assignment whose workspace is READY.
    * ``--agent`` is the convenience path kept from phase 2: it creates the
      assignment, prepares its workspace and starts it.

    The agent is started before anything is recorded, so a failure to launch it
    leaves no event claiming otherwise.
    """
    console = build_console()

    if agent is not None and assignment is not None:
        console.print(
            "[bold red]Error:[/] --agent and --assignment cannot be combined. "
            "Use --assignment to start an existing assignment, or --agent to create, "
            "prepare and start a new one."
        )
        raise typer.Exit(2)

    with handled_errors(console):
        context = build_context()
        service = StartAssignmentService(context.services, paths=context.workspace_paths)
        started = asyncio.run(
            service.start_existing(task_id, assignment)
            if assignment is not None
            else service.execute(task_id, agent or "fake")
        )

    render_started_in_workspace(console, started)


@task_app.command("assignments")
def assignments(
    task_id: Annotated[str, typer.Argument(help="Task whose assignments to list.")],
) -> None:
    """List the assignments of a task with their derived readiness.

    Readiness is computed from the current state of the dependencies rather than
    stored, so it cannot drift: an assignment is ready when everything it waits
    on is COMPLETED and it has a workspace.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        views = asyncio.run(ListAssignmentsService(context.services).execute(task_id))

    render_assignments(console, views)


@task_app.command("complete-assignment")
def complete_assignment(
    task_id: Annotated[str, typer.Argument(help="Task the assignment belongs to.")],
    assignment: Annotated[
        str,
        typer.Option("--assignment", "-a", help="Assignment to complete."),
    ],
    summary: Annotated[
        str,
        typer.Option("--summary", help="What the assignment produced."),
    ],
    checkpoint: Annotated[
        bool,
        typer.Option("--checkpoint", help="Capture a checkpoint before completing."),
    ] = False,
) -> None:
    """Mark a running ``fake`` assignment complete, unblocking what waits on it.

    A development tool, not a feature. It is limited to the built-in fake agent
    on purpose: FlowMarshal decides a real agent is finished from verification,
    never from an assertion. Real execution arrives in phase 5.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        completed = asyncio.run(
            CompleteAssignmentService(context.services).execute(
                task_id, assignment, summary=summary, with_checkpoint=checkpoint
            )
        )

    render_completed_assignment(console, completed)


@task_app.command("rebuild-state")
def rebuild_state(
    task_id: Annotated[str, typer.Argument(help="Task whose projection to rebuild.")],
    check: Annotated[
        bool,
        typer.Option("--check", help="Report differences without writing. Exits 1 on drift."),
    ] = False,
) -> None:
    """Rebuild ``state.yaml`` from the event log.

    The projection is a cache; the log is the truth. With ``--check`` nothing is
    written and a stale cache produces a non-zero exit code, which makes it
    usable from a script.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        outcome = asyncio.run(
            RebuildTaskStateService(context.services).execute(task_id, check_only=check)
        )

    render_rebuild(console, outcome, check_only=check)

    if check and not outcome.matches:
        raise typer.Exit(1)
