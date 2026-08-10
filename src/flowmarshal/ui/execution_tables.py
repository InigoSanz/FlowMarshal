"""Rich renderings for capabilities, runs and executions."""

from __future__ import annotations

from collections.abc import Sequence

from rich.box import SIMPLE_HEAD
from rich.console import Console
from rich.table import Table

from flowmarshal.application.accept_assignment import AcceptancePreview, AcceptedAssignment
from flowmarshal.application.continue_assignment import ContinuationOutcome
from flowmarshal.application.execution_queries import (
    ExecutionDetail,
    ExecutionView,
    ReconcileExecutionsReport,
)
from flowmarshal.application.run_task import RunReport
from flowmarshal.application.supervisor import ExecutionReport
from flowmarshal.domain.capabilities import (
    AgentRuntimeCapabilities,
    CapabilitySupport,
    HeadlessSafetyLevel,
)
from flowmarshal.domain.runs import ExecutionStatus
from flowmarshal.domain.scope import ScopeFindingKind, ScopeReport

__all__ = [
    "render_acceptance",
    "render_acceptance_preview",
    "render_capability_matrix",
    "render_continuation",
    "render_execution_detail",
    "render_execution_list",
    "render_reconcile_report",
    "render_run_report",
    "render_scope_report",
]

_SAFETY_STYLES: dict[HeadlessSafetyLevel, str] = {
    HeadlessSafetyLevel.SAFE_HEADLESS: "bold green",
    HeadlessSafetyLevel.READ_ONLY_HEADLESS: "cyan",
    HeadlessSafetyLevel.INTERACTIVE_REQUIRED: "yellow",
    HeadlessSafetyLevel.UNAVAILABLE: "dim",
}

_STATUS_STYLES: dict[ExecutionStatus, str] = {
    ExecutionStatus.STARTING: "cyan",
    ExecutionStatus.RUNNING: "bold green",
    ExecutionStatus.SUCCEEDED: "green",
    ExecutionStatus.NEEDS_INPUT: "yellow",
    ExecutionStatus.BLOCKED_QUOTA: "magenta",
    ExecutionStatus.BLOCKED_PERMISSION: "magenta",
    ExecutionStatus.TIMED_OUT: "yellow",
    ExecutionStatus.INTERRUPTED: "yellow",
    ExecutionStatus.FAILED: "bold red",
}

_SUPPORT_MARKS: dict[CapabilitySupport, str] = {
    CapabilitySupport.SUPPORTED: "[green]yes[/]",
    CapabilitySupport.UNSUPPORTED: "[dim]no[/]",
    CapabilitySupport.UNKNOWN: "[yellow]?[/]",
}


def _status(status: ExecutionStatus) -> str:
    return f"[{_STATUS_STYLES[status]}]{status.value}[/]"


def _safety(level: HeadlessSafetyLevel) -> str:
    return f"[{_SAFETY_STYLES[level]}]{level.value}[/]"


def render_capability_matrix(
    console: Console, matrix: Sequence[AgentRuntimeCapabilities], *, verbose: bool = False
) -> None:
    """Render what each installed CLI can actually do."""
    table = Table(box=SIMPLE_HEAD, expand=False, pad_edge=False)
    table.add_column("Agent", style="bold", no_wrap=True)
    table.add_column("Installed", no_wrap=True)
    table.add_column("Version", no_wrap=True)
    table.add_column("Headless safety", no_wrap=True)
    table.add_column("Structured", no_wrap=True)
    table.add_column("Resume", no_wrap=True)
    table.add_column("Planning", no_wrap=True)
    table.add_column("Model", no_wrap=True)

    for item in matrix:
        structured = _SUPPORT_MARKS[item.structured_output.support]
        if item.structured_output.support.is_supported:
            structured = f"[green]{item.structured_output.format.value.lower()}[/]"
        table.add_row(
            item.agent_id,
            "[green]yes[/]" if item.installed else "[dim]no[/]",
            (item.version or "-")[:28],
            _safety(item.safety_level),
            structured,
            _SUPPORT_MARKS[item.session_resume.support],
            _SUPPORT_MARKS[item.planning.support],
            _SUPPORT_MARKS[item.model_selection],
        )

    console.print(table)

    for item in matrix:
        for note in item.notes:
            console.print(f"  [dim]{item.agent_id}: {note}[/]")

    if verbose:
        console.print("\n[bold]Evidence[/]")
        for item in matrix:
            for piece in item.evidence:
                console.print(
                    f"  [dim]{item.agent_id} ({piece.source.value.lower()}): {piece.detail}[/]"
                )

    console.print(
        "\n[dim]Capabilities are observed from --version and --help, never assumed. "
        "FlowMarshal does not pass flags that disable a provider's permission checks, "
        "so an agent whose only write mode is a bypass stays READ_ONLY_HEADLESS.[/]"
    )


def render_run_report(console: Console, report: RunReport) -> None:
    """Render the outcome of ``flowmarshal run``."""
    if report.dry_run:
        _render_dry_run(console, report)
        return

    if report.executed:
        console.print(f"[bold]Ran {len(report.executed)} execution(s)[/]")
        table = Table(box=SIMPLE_HEAD, expand=False, pad_edge=False)
        table.add_column("Execution", style="bold", no_wrap=True)
        table.add_column("Assignment", no_wrap=True)
        table.add_column("Agent", no_wrap=True)
        table.add_column("Status", no_wrap=True)
        table.add_column("Outcome", no_wrap=True)
        table.add_column("Elapsed", justify="right", no_wrap=True)
        table.add_column("Scope", no_wrap=True)

        for item in report.executed:
            record = item.record
            violations = len(item.scope.violations) if item.scope else 0
            table.add_row(
                record.execution_id,
                record.assignment_id,
                record.agent_id,
                _status(record.status),
                record.outcome.value if record.outcome else "-",
                f"{record.duration_seconds:.1f}s",
                f"[red]{violations}[/]" if violations else "[green]ok[/]",
            )
        console.print(table)
    else:
        console.print("[dim]No agent was started.[/]")

    _render_skipped(console, report)

    if report.interrupted:
        console.print(
            "\n[yellow]Interrupted.[/] Every process was stopped and recorded. "
            "Nothing was reverted: your worktrees still hold whatever the agents wrote."
        )

    _render_next_steps(console, report)


def _render_dry_run(console: Console, report: RunReport) -> None:
    console.print("[bold]Dry run[/] - nothing was started, nothing was recorded.\n")
    if not report.planned:
        console.print("[dim]Nothing is runnable right now.[/]")

    for item in report.planned:
        console.print(f"[bold]{item.assignment.assignment_id}[/] on [bold]{item.agent_id}[/]")
        console.print(f"  workspace     {item.workspace_path or '(would be created)'}")
        console.print(f"  depends on    {', '.join(item.dependencies) or '-'}")
        console.print(f"  model         {item.model or '(provider default)'}")
        console.print(f"  safety        {_safety(item.safety_level)}")
        console.print(f"  prompt        {item.prompt_characters} characters, on stdin")
        if item.invocation is not None:
            rendered = " ".join(item.invocation.redacted_command())
            console.print(f"  would run     {rendered}")
        if item.detail:
            console.print(f"  [yellow]blocked[/]      {item.detail}")
        console.print()

    _render_skipped(console, report)


def _render_skipped(console: Console, report: RunReport) -> None:
    """Say why each assignment was left alone, and what would unblock it."""
    for skipped in report.skipped:
        console.print(f"  [yellow]skipped[/] {skipped.assignment.assignment_id}: {skipped.reason}")
        if skipped.suggested_command:
            console.print(f"    [dim]{skipped.suggested_command}[/]")


def _render_next_steps(console: Console, report: RunReport) -> None:
    if report.waiting_for_acceptance:
        console.print(
            f"\n[bold]{len(report.waiting_for_acceptance)} assignment(s) finished a turn "
            f"and need review.[/] A real agent's work is not complete until a human "
            f"accepts it; automated verification arrives in phase 7."
        )
        for assignment in report.waiting_for_acceptance:
            console.print(
                f"  flowmarshal task accept-assignment {report.task_id} "
                f"--assignment {assignment.assignment_id}"
            )

    blocked = [item for item in report.executed if item.record.status.value.startswith("BLOCKED")]
    for item in blocked:
        summary = item.state.execution(item.record.execution_id)
        if summary and summary.suggested_command:
            console.print(f"\n[yellow]{item.record.assignment_id}[/]: {summary.blocked_detail}")
            console.print(f"  {summary.suggested_command}")


def render_execution_list(console: Console, views: Sequence[ExecutionView]) -> None:
    """Render ``flowmarshal execution list``."""
    if not views:
        console.print("[dim]No executions yet.[/]")
        return

    table = Table(box=SIMPLE_HEAD, expand=False, pad_edge=False)
    table.add_column("Execution", style="bold", no_wrap=True)
    table.add_column("Assignment", no_wrap=True)
    table.add_column("Agent", no_wrap=True)
    table.add_column("Trigger", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("PID", justify="right", no_wrap=True)
    table.add_column("Elapsed", justify="right", no_wrap=True)
    table.add_column("Session", no_wrap=True)

    for view in views:
        summary = view.summary
        pid = str(summary.process_id) if summary.process_id else "-"
        if view.alive is False:
            pid = f"[red]{pid} gone[/]"
        elif view.alive is True:
            pid = f"[green]{pid}[/]"

        table.add_row(
            summary.execution_id,
            summary.assignment_id,
            summary.agent_id,
            summary.trigger.value,
            _status(summary.status),
            pid,
            f"{summary.duration_seconds:.1f}s" if summary.duration_seconds else "-",
            (summary.session_id or "-")[:14],
        )

    console.print(table)


def render_execution_detail(console: Console, detail: ExecutionDetail) -> None:
    """Render ``flowmarshal execution show``."""
    record = detail.record
    console.print(f"[bold]{record.execution_id}[/]  {_status(record.status)}")
    console.print(f"  assignment  {record.assignment_id} ({record.agent_id})")
    console.print(f"  trigger     {record.trigger.value}")
    console.print(f"  profile     {record.invocation_profile}")
    console.print(f"  safety      {_safety(record.safety_level)}")
    console.print(f"  started     {record.started_at.strftime('%Y-%m-%d %H:%M:%SZ')}")
    if record.finished_at:
        console.print(f"  finished    {record.finished_at.strftime('%Y-%m-%d %H:%M:%SZ')}")
    console.print(f"  duration    {record.duration_seconds:.1f}s")
    console.print(f"  exit code   {record.exit_code if record.exit_code is not None else '-'}")
    console.print(f"  outcome     {record.outcome.value if record.outcome else '-'}")
    if record.session:
        console.print(f"  session     {record.session.native_id}")
    if record.model:
        console.print(f"  model       {record.model}")
    if detail.alive is not None:
        console.print(f"  process     {'alive' if detail.alive else 'gone'}")

    console.print(f"\n  command     {' '.join(record.redacted_command)}")
    console.print("  [dim](arguments are redacted; the prompt travelled on stdin)[/]")

    if record.summary:
        console.print(f"\n[bold]What the agent reported[/]\n  {record.summary}")
        console.print("  [dim]Its own account, not a verified result.[/]")
    if record.detail:
        console.print(f"\n[bold]What FlowMarshal concluded[/]\n  {record.detail}")

    if record.stdout_truncated or record.stderr_truncated:
        console.print("\n[yellow]Some output was truncated at the configured limit.[/]")

    for title, lines in (
        ("stdout", detail.stdout_tail),
        ("stderr", detail.stderr_tail),
    ):
        if lines:
            console.print(f"\n[bold]Last {title} lines[/]")
            for line in lines:
                console.print(f"  [dim]{line}[/]")


def render_scope_report(console: Console, scope: ScopeReport) -> None:
    """Render what an execution changed against what it claimed."""
    if scope.is_clean and not scope.findings:
        console.print("[dim]No changes were detected in the workspace.[/]")
        return

    counts: dict[ScopeFindingKind, int] = {}
    for finding in scope.findings:
        counts[finding.kind] = counts.get(finding.kind, 0) + 1

    console.print(f"[bold]Scope[/] ({scope.checked_paths} changed path(s))")
    for kind, count in sorted(counts.items(), key=lambda item: item[0].value):
        style = "red" if kind.is_violation else "dim"
        console.print(f"  [{style}]{kind.value}[/]: {count}")

    for finding in scope.violations:
        console.print(f"  [red]![/] {finding.path} - {finding.detail}")

    if scope.unexpected_commits:
        console.print(f"\n[yellow]The agent created {len(scope.unexpected_commits)} commit(s):[/]")
        for commit in scope.unexpected_commits[:10]:
            console.print(f"  {commit}")
        console.print(
            "  [dim]FlowMarshal owns the branch lifecycle and did not ask for these. "
            "They were left exactly as they are.[/]"
        )


def render_acceptance_preview(console: Console, preview: AcceptancePreview) -> None:
    """Show what is about to be accepted."""
    assignment = preview.assignment
    console.print(f"[bold]About to accept[/] {assignment.assignment_id} ({assignment.agent_id})")
    if preview.execution is not None:
        console.print(f"  execution   {preview.execution.execution_id}")
        console.print(f"  finished    {preview.execution.status.value}")
    console.print(f"  changes     {len(preview.changes)} file(s)")
    for change in preview.changes[:20]:
        console.print(f"    {change.path}")
    if preview.summary:
        console.print(f"\n  agent said: {preview.summary}")

    console.print()
    render_scope_report(console, preview.scope)


def render_acceptance(console: Console, accepted: AcceptedAssignment) -> None:
    """Confirm an acceptance."""
    console.print(f"[bold green]Accepted[/] {accepted.assignment.assignment_id}")
    if accepted.checkpoint is not None:
        console.print(f"  checkpoint  {accepted.checkpoint.manifest.checkpoint_id}")
    if accepted.unblocked:
        console.print(f"  unblocked   {', '.join(accepted.unblocked)}")
    else:
        console.print("  [dim]nothing was waiting on this assignment[/]")
    console.print(
        "\n[dim]Human acceptance; automated verification is not implemented until phase 7.[/]"
    )


def render_continuation(console: Console, outcome: ContinuationOutcome) -> None:
    """Confirm another turn on the same assignment."""
    record = outcome.report.record
    console.print(
        f"[bold]Continued[/] {record.assignment_id} with a new execution {record.execution_id}"
    )
    if outcome.started_new_session:
        console.print(
            "  [dim]a new provider session was started: this CLI cannot resume one, so the "
            "agent was given the task, the workspace state and your message again[/]"
        )
    else:
        console.print(f"  resumed     session {outcome.resumed_session_id}")

    console.print(f"  status      {_status(record.status)}")
    if record.summary:
        console.print(f"  reported    {record.summary}")
    if outcome.report.scope is not None:
        console.print()
        render_scope_report(console, outcome.report.scope)


def render_execution_report(console: Console, report: ExecutionReport) -> None:
    """Confirm one execution outside a run."""
    record = report.record
    console.print(f"[bold]{record.execution_id}[/] {_status(record.status)}")
    console.print(f"  logs        {report.logs_dir}")
    if record.summary:
        console.print(f"  reported    {record.summary}")


def render_reconcile_report(
    console: Console, report: ReconcileExecutionsReport, *, repair: bool
) -> None:
    """Render ``flowmarshal execution reconcile``."""
    if report.is_consistent and not report.repaired and not report.stale:
        console.print("[bold green]Every recorded execution matches a live process.[/]")
        return

    for item in report.stale:
        style = "yellow" if item.repairable else "cyan"
        console.print(
            f"  [{style}]{item.reason.value}[/] {item.summary.execution_id} "
            f"({item.summary.assignment_id}): {item.detail}"
        )

    if report.repaired:
        console.print(
            f"\n[bold green]Closed {len(report.repaired)} abandoned execution(s)[/] as "
            f"INTERRUPTED: {', '.join(report.repaired)}"
        )
        console.print(
            "  [dim]No process was signalled and no file was deleted. The worktrees still "
            "hold whatever those agents wrote.[/]"
        )
    elif not repair and report.repairable:
        console.print(
            f"\n[dim]{len(report.repairable)} execution(s) can be closed with "
            f"'flowmarshal execution reconcile {report.task_id} --repair'.[/]"
        )
