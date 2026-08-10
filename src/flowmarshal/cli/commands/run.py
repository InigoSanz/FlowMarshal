"""``flowmarshal run``: drive a task's assignments with real agents."""

from __future__ import annotations

import asyncio
from typing import Annotated

import typer
from rich.console import Console

from flowmarshal.application.run_task import RunOptions, RunReport, RunTaskService
from flowmarshal.cli.context import AppContext, build_context, handled_errors
from flowmarshal.config.models import MAX_PARALLEL_AGENTS
from flowmarshal.ui.console import build_console
from flowmarshal.ui.execution_tables import render_run_report

__all__ = ["run"]


def run(
    task_id: Annotated[str, typer.Argument(help="Task to work on.")],
    max_parallel: Annotated[
        int | None,
        typer.Option(
            "--max-parallel",
            help="Agents to run at once. Defaults to execution.max_parallel.",
            min=1,
            max=MAX_PARALLEL_AGENTS,
        ),
    ] = None,
    assignment: Annotated[
        str | None,
        typer.Option("--assignment", "-a", help="Limit the run to one assignment."),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Show what would run. Starts no process."),
    ] = False,
    model: Annotated[
        list[str] | None,
        typer.Option("--model", help="Model override as agent=model. Repeat per agent."),
    ] = None,
    timeout: Annotated[
        float | None,
        typer.Option("--timeout", help="Seconds before an agent is stopped.", min=1),
    ] = None,
) -> None:
    """Run every assignment that can run, in parallel where the plan allows.

    Re-running continues from where the task stands; it never starts over. An
    agent that finishes cleanly leaves its assignment waiting for you to accept
    it, so a run usually ends by telling you what needs reviewing.

    Ctrl+C stops every agent, records the interruption and leaves the worktrees
    untouched.
    """
    console = build_console()
    models = _parse_models(console, model or [])

    with handled_errors(console):
        context = build_context()
        options = RunOptions(
            max_parallel=max_parallel or context.config.execution.max_parallel,
            assignment_id=assignment,
            dry_run=dry_run,
            models=models,
            timeout_seconds=timeout,
        )
        service = RunTaskService(
            context.services,
            context.executions,
            context.capabilities,
            context.supervisor(),
            settings=context.config.execution,
        )

        if dry_run:
            # No lease: a dry run mutates nothing, so it must not lock out the
            # process that is actually working.
            report = asyncio.run(service.execute(task_id, options))
        else:
            report = asyncio.run(_run_with_lease(context, task_id, options, service))

    render_run_report(console, report)

    # A non-zero exit means "this run needs you", which is what makes it usable
    # from a script: either an execution ended badly, or nothing could run and
    # something is waiting on a decision.
    if report.dry_run:
        return
    if report.needs_attention or (not report.executed and report.skipped):
        raise typer.Exit(1)


async def _run_with_lease(
    context: AppContext, task_id: str, options: RunOptions, service: RunTaskService
) -> RunReport:
    """Hold the single-writer lease for the whole run.

    Read-only commands stay available in another terminal; a second mutating
    command is refused with a message naming this process (ADR-0015).
    """
    async with context.leases.hold(task_id, command=f"flowmarshal run {task_id}"):
        return await service.execute(task_id, options)


def _parse_models(console: Console, values: list[str]) -> dict[str, str]:
    """Parse ``--model agent=model`` pairs.

    A malformed pair is refused rather than ignored: silently dropping it would
    run an agent on a different model than the user asked for.
    """
    models: dict[str, str] = {}
    for value in values:
        agent, separator, name = value.partition("=")
        if not separator or not agent.strip() or not name.strip():
            console.print(
                f"[bold red]Error:[/] --model expects agent=model, got {value!r}. "
                f"Example: --model claude=some-model-name"
            )
            raise typer.Exit(2)
        models[agent.strip()] = name.strip()
    return models
