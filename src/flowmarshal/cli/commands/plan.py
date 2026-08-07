"""``flowmarshal plan``.

These commands only parse arguments, call one use case and render the result.
No YAML is opened here, no Git is run, no digest is computed and no assignment
is created: all of that belongs to the application layer.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Annotated

import typer

from flowmarshal.application.approve_plan import ApprovePlanService, RejectPlanService
from flowmarshal.application.plan_authoring import (
    GeneratePlanService,
    ImportPlanService,
    RegeneratePlanService,
    RevisePlanService,
)
from flowmarshal.application.plan_queries import (
    ListPlansService,
    ShowPlanService,
    ValidatePlanService,
)
from flowmarshal.cli.context import build_context, handled_errors
from flowmarshal.domain.plans import PlanExecutionMode
from flowmarshal.ui.console import build_console
from flowmarshal.ui.plan_tables import (
    render_approval_preview,
    render_approved_plan,
    render_graph,
    render_plan_list,
    render_plan_view,
    render_recorded_revision,
    render_validation,
)

__all__ = ["plan_app"]

plan_app = typer.Typer(
    name="plan",
    help=(
        "Propose, review and approve how a task is split between agents.\n\n"
        "A plan is a proposal: nothing is created until it is approved."
    ),
    no_args_is_help=True,
)


def _reject_conflicting_agents(agents: list[str] | None, use_all: bool) -> None:
    """``--agents all`` and ``--agent`` say two different things."""
    if use_all and agents:
        console = build_console(stderr=True)
        console.print(
            "[bold red]Error:[/] --agents all and --agent cannot be combined. "
            "Use --agents all to consider every enabled agent, or repeat --agent to "
            "name the candidates yourself."
        )
        raise typer.Exit(2)


@plan_app.command("generate")
def generate(
    task_id: Annotated[str, typer.Argument(help="Task to plan.")],
    coordinator: Annotated[
        str,
        typer.Option("--coordinator", help="Agent asked to produce the plan."),
    ] = "fake",
    agent: Annotated[
        list[str] | None,
        typer.Option("--agent", help="Candidate agent for the work. Repeat for several."),
    ] = None,
    agents: Annotated[
        str | None,
        typer.Option("--agents", help="Pass 'all' to consider every enabled agent."),
    ] = None,
    mode: Annotated[
        PlanExecutionMode | None,
        typer.Option("--mode", help="Preferred execution mode. The planner may disagree."),
    ] = None,
    max_assignments: Annotated[
        int | None,
        typer.Option("--max-assignments", help="Upper bound on the number of assignments.", min=1),
    ] = None,
) -> None:
    """Ask a coordinating agent for a plan and record it as revision 1.

    Nothing is materialised: no assignment, no branch, no worktree and no
    process. The proposal is validated and stored so it can be read, revised and
    only then approved.
    """
    console = build_console()
    use_all = (agents or "").lower() == "all"
    if agents is not None and not use_all:
        console.print("[bold red]Error:[/] --agents only accepts 'all'. Use --agent to name one.")
        raise typer.Exit(2)
    _reject_conflicting_agents(agent, use_all)

    with handled_errors(console):
        context = build_context()
        recorded = asyncio.run(
            GeneratePlanService(context.services, context.plans).execute(
                task_id,
                coordinator=coordinator,
                agents=list(agent) if agent else None,
                use_all_agents=use_all,
                preferred_mode=mode,
                max_assignments=max_assignments,
            )
        )

    render_recorded_revision(console, recorded)


@plan_app.command("import")
def import_plan(
    task_id: Annotated[str, typer.Argument(help="Task the plan belongs to.")],
    file: Annotated[
        Path,
        typer.Option("--file", "-f", help="Plan document to import."),
    ],
) -> None:
    """Import a hand-written plan as a proposal.

    It goes through exactly the same validation as a generated one, and it is
    still only a proposal: importing never approves.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        recorded = asyncio.run(
            ImportPlanService(context.services, context.plans).execute(task_id, file)
        )

    render_recorded_revision(console, recorded)


@plan_app.command("list")
def list_plans(
    task_id: Annotated[str, typer.Argument(help="Task whose plans to list.")],
) -> None:
    """List the plans of a task with their status and latest revision."""
    console = build_console()

    with handled_errors(console):
        context = build_context()
        summaries = asyncio.run(ListPlansService(context.services).execute(task_id))

    render_plan_list(console, summaries)


@plan_app.command("show")
def show(
    task_id: Annotated[str, typer.Argument(help="Task the plan belongs to.")],
    plan: Annotated[str, typer.Option("--plan", help="Plan id, e.g. PLAN-A1B2C3D4.")],
    revision: Annotated[
        int | None,
        typer.Option("--revision", help="Revision to show. Defaults to the latest.", min=1),
    ] = None,
) -> None:
    """Show one revision in full: assignments, graph, criteria and validation.

    The stored digest is verified while reading, so an artefact edited on disk
    is reported rather than displayed as if it were the recorded plan.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        view = asyncio.run(
            ShowPlanService(context.services, context.plans).execute(
                task_id, plan, revision=revision
            )
        )

    render_plan_view(console, view)


@plan_app.command("validate")
def validate(
    task_id: Annotated[str, typer.Argument(help="Task the plan belongs to.")],
    plan: Annotated[str, typer.Option("--plan", help="Plan to validate.")],
    revision: Annotated[
        int | None,
        typer.Option("--revision", help="Revision to validate. Defaults to the latest.", min=1),
    ] = None,
    strict: Annotated[
        bool,
        typer.Option("--strict", help="Treat warnings as failures. Exits 1."),
    ] = False,
) -> None:
    """Re-validate a stored revision without changing anything.

    Exits 1 when errors are found, so it can gate a script. ``--strict`` extends
    that to warnings.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        view = asyncio.run(
            ValidatePlanService(context.services, context.plans).execute(
                task_id, plan, revision=revision
            )
        )

    console.print(f"[bold]{view.plan.plan_id}[/] revision {view.revision.revision}")
    render_validation(console, view.validation)

    if view.validation.has_errors or (strict and view.validation.warnings):
        raise typer.Exit(1)


@plan_app.command("revise")
def revise(
    task_id: Annotated[str, typer.Argument(help="Task the plan belongs to.")],
    plan: Annotated[str, typer.Option("--plan", help="Plan to add a revision to.")],
    file: Annotated[Path, typer.Option("--file", "-f", help="Edited plan document.")],
    reason: Annotated[
        str,
        typer.Option("--reason", help="Why the plan is being revised."),
    ],
) -> None:
    """Record an edited plan as a new revision.

    The previous revision is left byte-for-byte as it was: revisions are
    immutable, and an edit is a new one (ADR-0010).
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        recorded = asyncio.run(
            RevisePlanService(context.services, context.plans).execute(
                task_id, plan, file, reason=reason
            )
        )

    render_recorded_revision(console, recorded)


@plan_app.command("regenerate")
def regenerate(
    task_id: Annotated[str, typer.Argument(help="Task the plan belongs to.")],
    plan: Annotated[str, typer.Option("--plan", help="Plan to regenerate.")],
    coordinator: Annotated[
        str | None,
        typer.Option("--coordinator", help="Planner to use. Defaults to the plan's own."),
    ] = None,
    agent: Annotated[
        list[str] | None,
        typer.Option("--agent", help="Replace the candidate agents. Repeat for several."),
    ] = None,
    agents: Annotated[
        str | None,
        typer.Option("--agents", help="Pass 'all' to consider every enabled agent."),
    ] = None,
    reason: Annotated[
        str,
        typer.Option("--reason", help="Why the plan is being regenerated."),
    ] = "Regenerated from fresh context",
) -> None:
    """Ask the planner again with fresh context, keeping the same plan.

    The previous revision is handed to the planner as a reference and stays on
    disk untouched.
    """
    console = build_console()
    use_all = (agents or "").lower() == "all"
    if agents is not None and not use_all:
        console.print("[bold red]Error:[/] --agents only accepts 'all'. Use --agent to name one.")
        raise typer.Exit(2)
    _reject_conflicting_agents(agent, use_all)

    with handled_errors(console):
        context = build_context()
        recorded = asyncio.run(
            RegeneratePlanService(context.services, context.plans).execute(
                task_id,
                plan,
                coordinator=coordinator,
                agents=list(agent) if agent else None,
                use_all_agents=use_all,
                reason=reason,
            )
        )

    render_recorded_revision(console, recorded)


@plan_app.command("approve")
def approve(
    task_id: Annotated[str, typer.Argument(help="Task the plan belongs to.")],
    plan: Annotated[str, typer.Option("--plan", help="Plan to approve.")],
    revision: Annotated[
        int,
        typer.Option("--revision", help="Revision being approved. Required, and explicit.", min=1),
    ],
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="Skip the confirmation prompt."),
    ] = False,
    accept_warnings: Annotated[
        bool,
        typer.Option("--accept-warnings", help="Approve despite validation warnings."),
    ] = False,
) -> None:
    """Approve a revision and create every assignment it proposed.

    The revision is named on purpose and must still be the latest: approving by
    plan id alone would let a revision that arrived since you last looked slip
    through unread.

    All the assignments are created by a single event, so there is no observable
    state in which half a plan exists (ADR-0011). They land in ``PENDING``: no
    branch, no worktree and no agent is started here.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        service = ApprovePlanService(context.services, context.plans)

        preview = asyncio.run(service.preview(task_id, plan, revision))
        render_approval_preview(console, preview)
        _confirm(yes=yes, plan_id=plan, revision=revision)

        approved = asyncio.run(
            service.execute(task_id, plan, revision, accept_warnings=accept_warnings)
        )

    render_approved_plan(console, approved)


def _confirm(*, yes: bool, plan_id: str, revision: int) -> None:
    """Ask before materialising, unless told not to.

    Without a terminal there is nobody to ask, so ``--yes`` becomes mandatory
    rather than being assumed.
    """
    if yes:
        return
    if not sys.stdin.isatty():
        build_console(stderr=True).print(
            "[bold red]Error:[/] approval needs confirmation. Re-run with --yes to approve "
            "non-interactively."
        )
        raise typer.Exit(2)
    if not typer.confirm(f"Approve {plan_id} revision {revision} and create its assignments?"):
        raise typer.Abort


@plan_app.command("reject")
def reject(
    task_id: Annotated[str, typer.Argument(help="Task the plan belongs to.")],
    plan: Annotated[str, typer.Option("--plan", help="Plan to reject.")],
    reason: Annotated[
        str,
        typer.Option("--reason", help="Why the plan is being rejected."),
    ],
) -> None:
    """Turn a plan down.

    Nothing is deleted: the revisions stay on disk and the rejection is recorded
    with its reason, because why a plan was refused is worth as much as the plan.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        rejected = asyncio.run(
            RejectPlanService(context.services, context.plans).execute(task_id, plan, reason=reason)
        )

    console.print(
        f"[bold]Rejected[/] {rejected.plan_id} at revision {rejected.latest_revision_number}."
    )
    console.print(f"  reason  {rejected.rejection_reason}")
    console.print("[dim]The revisions were kept. Generate a new plan to try a different split.[/]")


@plan_app.command("graph")
def graph(
    task_id: Annotated[str, typer.Argument(help="Task the plan belongs to.")],
    plan: Annotated[str, typer.Option("--plan", help="Plan to draw.")],
    revision: Annotated[
        int | None,
        typer.Option("--revision", help="Revision to draw. Defaults to the latest.", min=1),
    ] = None,
) -> None:
    """Show the dependency graph as parallelisable levels.

    Everything on the same level can run at once; a level cannot start until the
    one above it is complete.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        view = asyncio.run(
            ShowPlanService(context.services, context.plans).execute(
                task_id, plan, revision=revision
            )
        )

    console.print(f"[bold]{view.plan.plan_id}[/] revision {view.revision.revision}")
    render_graph(
        console,
        view.graph,
        {item.key: item.agent for item in view.revision.assignments},
    )
