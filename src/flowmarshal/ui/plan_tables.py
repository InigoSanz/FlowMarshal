"""Rich renderings for the planning commands."""

from __future__ import annotations

from collections.abc import Sequence

from rich.box import SIMPLE_HEAD
from rich.console import Console
from rich.table import Table

from flowmarshal.application.approve_plan import ApprovalPreview, ApprovedPlan
from flowmarshal.application.complete_assignment import CompletedAssignment
from flowmarshal.application.plan_queries import AssignmentView, PlanSummary, PlanView
from flowmarshal.application.plan_revisions import RecordedRevision
from flowmarshal.domain.assignments import AssignmentStatus
from flowmarshal.domain.path_claims import PathClaimMode
from flowmarshal.domain.plan_validation import (
    PlanValidationResult,
    PlanValidationSeverity,
)
from flowmarshal.domain.plans import PlanStatus
from flowmarshal.domain.readiness import AssignmentReadiness
from flowmarshal.planning.dag import DependencyGraph

__all__ = [
    "render_approval_preview",
    "render_approved_plan",
    "render_assignments",
    "render_completed_assignment",
    "render_graph",
    "render_plan_list",
    "render_plan_view",
    "render_recorded_revision",
    "render_validation",
]

_PLAN_STATUS_STYLES: dict[PlanStatus, str] = {
    PlanStatus.PROPOSED: "cyan",
    PlanStatus.APPROVED: "bold green",
    PlanStatus.REJECTED: "red",
    PlanStatus.SUPERSEDED: "dim",
}

_SEVERITY_STYLES: dict[PlanValidationSeverity, str] = {
    PlanValidationSeverity.ERROR: "bold red",
    PlanValidationSeverity.WARNING: "yellow",
    PlanValidationSeverity.INFO: "cyan",
}

_READINESS_STYLES: dict[AssignmentReadiness, str] = {
    AssignmentReadiness.READY_TO_START: "bold green",
    AssignmentReadiness.WAITING_FOR_DEPENDENCIES: "yellow",
    AssignmentReadiness.NOT_PREPARED: "cyan",
    AssignmentReadiness.ALREADY_RUNNING: "blue",
    AssignmentReadiness.TERMINAL: "dim",
}

_ASSIGNMENT_STATUS_STYLES: dict[AssignmentStatus, str] = {
    AssignmentStatus.PENDING: "dim",
    AssignmentStatus.READY: "cyan",
    AssignmentStatus.RUNNING: "bold green",
    AssignmentStatus.WAITING_FOR_USER: "yellow",
    AssignmentStatus.COMPLETED: "green",
    AssignmentStatus.FAILED: "bold red",
    AssignmentStatus.BLOCKED: "yellow",
    AssignmentStatus.BLOCKED_QUOTA: "magenta",
    AssignmentStatus.HANDED_OFF: "blue",
    AssignmentStatus.CANCELLED: "dim",
}


def _plan_status(status: PlanStatus) -> str:
    return f"[{_PLAN_STATUS_STYLES[status]}]{status.value}[/]"


def _short_digest(digest: str) -> str:
    """First 12 hex characters, enough to compare by eye."""
    return digest.removeprefix("sha256:")[:12]


def render_validation(console: Console, result: PlanValidationResult) -> None:
    """Render a validation report, most severe first."""
    if result.is_clean:
        console.print("[bold green]No issues found.[/]")
        return

    table = Table(box=SIMPLE_HEAD, expand=False, pad_edge=False)
    table.add_column("Severity", no_wrap=True)
    table.add_column("Code", style="bold", no_wrap=True)
    table.add_column("Where", overflow="fold")
    table.add_column("Detail", overflow="fold")

    for severity in (
        PlanValidationSeverity.ERROR,
        PlanValidationSeverity.WARNING,
        PlanValidationSeverity.INFO,
    ):
        for issue in (item for item in result.issues if item.severity is severity):
            detail = issue.message
            if issue.suggestion:
                detail = f"{detail}\n[dim]{issue.suggestion}[/]"
            table.add_row(
                f"[{_SEVERITY_STYLES[severity]}]{severity.value}[/]",
                issue.code.value,
                issue.location or "-",
                detail,
            )

    console.print(table)
    console.print(
        f"[dim]{len(result.errors)} error(s), {len(result.warnings)} warning(s), "
        f"{len(result.infos)} note(s).[/]"
    )


def render_graph(console: Console, graph: DependencyGraph, agents: dict[str, str]) -> None:
    """Render the dependency levels as plain text.

    Deliberately not a Graphviz render: a levelled list reads fine in a
    terminal and adds no dependency.
    """
    if graph.cycle is not None:
        console.print(f"[bold red]Cycle:[/] {' -> '.join(graph.cycle)}")
        return
    if not graph.levels:
        console.print("[dim]No assignments.[/]")
        return

    for index, level in enumerate(graph.levels):
        console.print(f"[bold]Level {index}[/]")
        for key in level:
            # Parenthesised, not bracketed: Rich would read "[fake]" as a style
            # tag and swallow the agent name.
            console.print(f"  {key} [dim]({agents.get(key, '?')})[/]")


def render_recorded_revision(console: Console, recorded: RecordedRevision) -> None:
    """Confirm a proposed or revised plan."""
    plan = recorded.plan
    revision = recorded.revision
    console.print(
        f"[bold green]Plan[/] [bold]{plan.plan_id}[/] revision [bold]{revision.revision}[/]"
    )
    console.print(f"  coordinator  {revision.coordinator_agent}")
    console.print(f"  candidates   {', '.join(revision.candidate_agents) or '-'}")
    console.print(f"  assignments  {len(revision.assignments)}")
    console.print(f"  digest       {_short_digest(recorded.stored.digest)}")
    console.print(f"  artefact     {recorded.stored.path}")

    validation = recorded.validation
    if validation.has_errors:
        console.print(
            f"\n[bold red]{len(validation.errors)} error(s)[/] - this revision cannot be "
            f"approved. Run 'flowmarshal plan show' for the detail."
        )
    elif validation.warnings:
        console.print(
            f"\n[yellow]{len(validation.warnings)} warning(s).[/] Approval will need "
            f"--accept-warnings."
        )
    else:
        console.print("\n[bold green]No issues found.[/]")

    console.print(
        f"\n[dim]Nothing has been created yet: a plan is a proposal. Approve it with "
        f"'flowmarshal plan approve {plan.task_id} --plan {plan.plan_id} "
        f"--revision {revision.revision}'.[/]"
    )


def render_plan_list(console: Console, summaries: Sequence[PlanSummary]) -> None:
    """Render ``flowmarshal plan list``."""
    if not summaries:
        console.print("[dim]No plans yet. Generate one with 'flowmarshal plan generate'.[/]")
        return

    table = Table(box=SIMPLE_HEAD, expand=False, pad_edge=False)
    table.add_column("Plan", style="bold", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("Rev", justify="right", no_wrap=True)
    table.add_column("Appr", justify="right", no_wrap=True)
    table.add_column("Coordinator", no_wrap=True)
    table.add_column("Asg", justify="right", no_wrap=True)
    table.add_column("Err", justify="right", no_wrap=True)
    table.add_column("Warn", justify="right", no_wrap=True)
    table.add_column("Created", no_wrap=True)

    for summary in summaries:
        plan = summary.plan
        table.add_row(
            plan.plan_id,
            _plan_status(plan.status),
            str(plan.latest_revision_number),
            str(plan.approved_revision) if plan.approved_revision else "-",
            plan.coordinator_agent,
            str(summary.latest.assignment_count if summary.latest else 0),
            f"[red]{summary.error_count}[/]" if summary.error_count else "0",
            f"[yellow]{summary.warning_count}[/]" if summary.warning_count else "0",
            plan.created_at.strftime("%Y-%m-%d %H:%M:%SZ"),
        )

    console.print(table)


def render_plan_view(console: Console, view: PlanView) -> None:
    """Render ``flowmarshal plan show``."""
    plan = view.plan
    revision = view.revision

    console.print(
        f"[bold]{plan.plan_id}[/] revision [bold]{revision.revision}[/]   "
        f"{_plan_status(plan.status)}"
    )
    console.print(f"  {revision.strategy.summary}")
    console.print(f"  mode         {revision.strategy.execution_mode.value}")
    console.print(f"  coordinator  {revision.coordinator_agent}")
    console.print(f"  digest       {_short_digest(view.reference.digest)}")
    if revision.strategy.rationale:
        console.print(f"  rationale    {revision.strategy.rationale}")

    console.print("\n[bold]Assignments[/]")
    table = Table(box=SIMPLE_HEAD, expand=False, pad_edge=False)
    table.add_column("Key", style="bold", no_wrap=True)
    table.add_column("Agent", no_wrap=True)
    table.add_column("Role", no_wrap=True)
    table.add_column("Depends on", overflow="fold")
    table.add_column("Criteria", no_wrap=True)
    for item in revision.assignments:
        table.add_row(
            item.key,
            item.agent,
            item.role,
            ", ".join(item.depends_on) or "-",
            ", ".join(item.acceptance_criteria) or "-",
        )
    console.print(table)

    for item in revision.assignments:
        console.print(f"  [dim]{item.key}: {item.goal}[/]")
        for claim in item.path_claims:
            marker = "owns" if claim.mode is PathClaimMode.OWNER else claim.mode.value.lower()
            console.print(f"    [dim]{marker:<9} {claim.pattern}[/]")

    console.print("\n[bold]Parallel levels[/]")
    render_graph(console, view.graph, {item.key: item.agent for item in revision.assignments})

    if view.acceptance_criteria:
        console.print("\n[bold]Acceptance criteria[/]")
        covered = {
            identifier for item in revision.assignments for identifier in item.acceptance_criteria
        }
        for identifier, text in view.acceptance_criteria:
            mark = "[green]covered[/]" if identifier in covered else "[red]uncovered[/]"
            console.print(f"  {identifier}  {text}  {mark}")

    console.print("\n[bold]Verification[/]")
    console.print(f"  required   {', '.join(revision.verification.required_checks) or '-'}")
    for key, checks in sorted(revision.verification.assignment_checks.items()):
        console.print(f"  {key:<10} {', '.join(checks)}")

    console.print("\n[bold]Integration[/]")
    console.print(f"  strategy   {revision.integration.strategy.value}")
    console.print(f"  order      {' -> '.join(revision.integration.order) or '-'}")
    if revision.integration.notes:
        console.print(f"  notes      {revision.integration.notes}")

    if revision.risks:
        console.print("\n[bold]Risks[/]")
        for risk in revision.risks:
            console.print(f"  {risk.severity.value:<7} {risk.description}")

    if revision.assumptions:
        console.print("\n[bold]Assumptions[/]")
        for assumption in revision.assumptions:
            console.print(f"  - {assumption}")

    if view.context is not None:
        snapshot = view.context
        console.print("\n[bold]Context snapshot[/]")
        console.print(f"  commit     {(snapshot.base_commit or '-')[:12]}")
        console.print(f"  tracked    {snapshot.tracked_file_count} file(s)")
        console.print(f"  detected   {', '.join(snapshot.detected_technologies) or '-'}")
        console.print(f"  read       {len(snapshot.included_files)} file(s)")
        if snapshot.truncated_files:
            console.print(f"  truncated  {len(snapshot.truncated_files)} file(s)")

    console.print("\n[bold]Validation[/]")
    render_validation(console, view.validation)


def render_approval_preview(console: Console, preview: ApprovalPreview) -> None:
    """Show what approving would do, before it does it."""
    console.print(
        f"[bold]About to approve[/] {preview.plan.plan_id} revision {preview.revision.revision}"
    )
    console.print(f"  digest       {_short_digest(preview.digest)}")
    console.print(f"  assignments  {preview.assignment_count}")
    console.print(f"  agents       {', '.join(preview.agents)}")
    console.print(f"  levels       {preview.graph.depth}")
    render_graph(
        console,
        preview.graph,
        {item.key: item.agent for item in preview.revision.assignments},
    )
    if preview.validation.warnings:
        console.print(f"\n[yellow]{len(preview.validation.warnings)} warning(s):[/]")
        for issue in preview.validation.warnings:
            console.print(f"  - {issue.code.value}: {issue.message}")


def render_approved_plan(console: Console, approved: ApprovedPlan) -> None:
    """Confirm an approval and the assignments it created."""
    console.print(
        f"[bold green]Approved[/] {approved.plan.plan_id} revision "
        f"{approved.plan.approved_revision}"
    )
    console.print(f"  assignments  {len(approved.assignments)} created, all PENDING")
    if approved.accepted_warnings:
        console.print(f"  warnings     {approved.accepted_warnings} accepted")

    table = Table(box=SIMPLE_HEAD, expand=False, pad_edge=False)
    table.add_column("Assignment", style="bold", no_wrap=True)
    table.add_column("Key", no_wrap=True)
    table.add_column("Agent", no_wrap=True)
    table.add_column("Depends on", overflow="fold")
    for item in approved.assignments:
        table.add_row(
            item.assignment_id,
            item.plan_assignment_key or "-",
            item.agent_id,
            ", ".join(item.depends_on) or "-",
        )
    console.print(table)

    console.print(
        f"\n[dim]No branches or worktrees were created. Prepare one with "
        f"'flowmarshal workspace prepare {approved.plan.task_id} --assignment <id>'.[/]"
    )


def render_assignments(console: Console, views: Sequence[AssignmentView]) -> None:
    """Render ``flowmarshal task assignments``."""
    if not views:
        console.print("[dim]No assignments yet.[/]")
        return

    table = Table(box=SIMPLE_HEAD, expand=False, pad_edge=False)
    table.add_column("Assignment", style="bold", no_wrap=True)
    table.add_column("Key", no_wrap=True)
    table.add_column("Agent", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("Readiness", no_wrap=True)
    table.add_column("Workspace", no_wrap=True)

    for view in views:
        assignment = view.assignment
        readiness = view.readiness.readiness
        table.add_row(
            assignment.assignment_id,
            assignment.plan_assignment_key or "-",
            assignment.agent_id,
            f"[{_ASSIGNMENT_STATUS_STYLES[assignment.status]}]{assignment.status.value}[/]",
            f"[{_READINESS_STYLES[readiness]}]{readiness.value}[/]",
            view.workspace.id if view.workspace else "-",
        )

    console.print(table)

    for view in views:
        if view.readiness.pending_dependencies:
            waiting = ", ".join(
                f"{item} ({status})" for item, status in view.readiness.pending_dependencies
            )
            console.print(f"  [dim]{view.assignment.assignment_id} waits for {waiting}[/]")
        if view.assignment.acceptance_criteria:
            console.print(
                f"  [dim]{view.assignment.assignment_id} covers "
                f"{', '.join(view.assignment.acceptance_criteria)}[/]"
            )


def render_completed_assignment(console: Console, completed: CompletedAssignment) -> None:
    """Confirm a manually completed fake assignment."""
    console.print(
        f"[bold green]Completed[/] {completed.assignment.assignment_id} "
        f"({completed.assignment.agent_id})"
    )
    console.print(f"  summary     {completed.assignment.completion_summary}")
    if completed.checkpoint is not None:
        console.print(f"  checkpoint  {completed.checkpoint.checkpoint_id}")
    if completed.unblocked:
        console.print(f"  unblocked   {', '.join(completed.unblocked)}")
    else:
        console.print("  [dim]nothing was waiting on this assignment[/]")
