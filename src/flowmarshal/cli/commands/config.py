"""``flowmarshal config``."""

from __future__ import annotations

import typer

from flowmarshal.cli.context import build_context, handled_errors
from flowmarshal.ui.console import build_console
from flowmarshal.ui.tables import render_configuration

__all__ = ["config_app"]

config_app = typer.Typer(
    name="config",
    help="Inspect FlowMarshal configuration.",
    no_args_is_help=True,
)


@config_app.command("show")
def show() -> None:
    """Show the effective configuration and the layers it was built from.

    Layers, in increasing precedence:

    1. ``%USERPROFILE%\\.flowmarshal\\config.yaml``
    2. ``<repository>\\.flowmarshal\\project.yaml``
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()

    render_configuration(console, context.loaded)

    if context.project_root is None:
        console.print(
            "\n[dim]No '.flowmarshal' directory found above the current path. "
            "Run 'flowmarshal init' to create one.[/]"
        )
