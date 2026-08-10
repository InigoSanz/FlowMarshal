"""The ``flowmarshal`` command line application."""

from __future__ import annotations

from typing import Annotated

import typer

from flowmarshal import get_version
from flowmarshal.cli.commands.agent import agent_app
from flowmarshal.cli.commands.checkpoint import checkpoint_app
from flowmarshal.cli.commands.config import config_app
from flowmarshal.cli.commands.doctor import doctor
from flowmarshal.cli.commands.execution import execution_app
from flowmarshal.cli.commands.handoff import handoff
from flowmarshal.cli.commands.init import init
from flowmarshal.cli.commands.logs import logs
from flowmarshal.cli.commands.plan import plan_app
from flowmarshal.cli.commands.run import run
from flowmarshal.cli.commands.status import status
from flowmarshal.cli.commands.task import task_app
from flowmarshal.cli.commands.workspace import workspace_app
from flowmarshal.cli.logging_setup import configure_logging
from flowmarshal.errors import FlowMarshalError
from flowmarshal.ui.console import build_console

__all__ = ["app", "main"]

app = typer.Typer(
    name="flowmarshal",
    help=(
        "Local supervisor for coding-agent CLIs on Windows.\n\n"
        "FlowMarshal drives the claude, codex, agent and agy commands you are "
        "already authenticated with. It never touches provider APIs or tokens."
    ),
    no_args_is_help=True,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)

app.command("doctor")(doctor)
app.command("init")(init)
app.command("status")(status)
app.command("logs")(logs)
app.command("handoff")(handoff)
app.command("run")(run)
app.add_typer(agent_app, name="agent")
app.add_typer(config_app, name="config")
app.add_typer(task_app, name="task")
app.add_typer(plan_app, name="plan")
app.add_typer(checkpoint_app, name="checkpoint")
app.add_typer(workspace_app, name="workspace")
app.add_typer(execution_app, name="execution")


def _version_callback(value: bool) -> None:
    if value:
        build_console().print(f"flowmarshal {get_version()}")
        raise typer.Exit


@app.callback()
def main_callback(
    version: Annotated[  # noqa: ARG001 - consumed by the eager callback
        bool,
        typer.Option(
            "--version",
            "-V",
            help="Show the FlowMarshal version and exit.",
            is_eager=True,
            callback=_version_callback,
        ),
    ] = False,
    verbose: Annotated[
        bool,
        typer.Option("--verbose", "-v", help="Enable debug logging and tracebacks."),
    ] = False,
) -> None:
    """Configure logging before any subcommand runs."""
    configure_logging(verbose=verbose)


def main() -> None:
    """Console-script entry point.

    Expected failures that escape a command are rendered as a single line on
    stderr; anything else keeps its traceback, because that is a FlowMarshal bug.
    """
    try:
        app()
    except FlowMarshalError as exc:  # pragma: no cover - commands handle their own
        build_console(stderr=True).print(f"[bold red]Error:[/] {exc}")
        raise SystemExit(exc.exit_code) from exc


if __name__ == "__main__":  # pragma: no cover
    main()
