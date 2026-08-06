"""``flowmarshal doctor``."""

from __future__ import annotations

import asyncio

import typer

from flowmarshal.cli.context import AppContext, build_context, handled_errors
from flowmarshal.diagnostics.context import DiagnosticContext
from flowmarshal.diagnostics.runner import build_default_checks, run_checks
from flowmarshal.domain.diagnostics import CheckResult
from flowmarshal.ui.console import build_console
from flowmarshal.ui.tables import render_diagnostics

__all__ = ["doctor"]


def doctor() -> None:
    """Inspect the environment: OS, Python, git, agent CLIs, Docker and repository.

    Never fails because a tool is missing - reporting that is the whole point.
    A non-zero exit means a check itself broke.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        results = asyncio.run(_collect(context))

    render_diagnostics(console, results)

    failures = [result for result in results if result.status.is_failure]
    if failures:
        console.print(
            f"[bold red]{len(failures)} check(s) could not be completed.[/] "
            f"Re-run with --verbose for tracebacks."
        )
        raise typer.Exit(1)


async def _collect(context: AppContext) -> tuple[CheckResult, ...]:
    diagnostics = DiagnosticContext(
        cwd=context.cwd,
        config=context.config,
        runner=context.runner,
        git=context.git,
        registry=context.registry,
    )
    return await run_checks(build_default_checks(diagnostics))
