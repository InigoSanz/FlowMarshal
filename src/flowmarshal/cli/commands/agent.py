"""``flowmarshal agent``."""

from __future__ import annotations

import asyncio
from typing import Annotated

import typer

from flowmarshal.cli.context import build_context, handled_errors
from flowmarshal.domain.agents import AgentProbeResult
from flowmarshal.ui.console import build_console
from flowmarshal.ui.tables import render_agents, render_probe

__all__ = ["agent_app"]

agent_app = typer.Typer(
    name="agent",
    help="Inspect the coding-agent CLIs FlowMarshal can drive.",
    no_args_is_help=True,
)


@agent_app.command("list")
def list_agents() -> None:
    """List the configured agents and the executable each one uses."""
    console = build_console()

    with handled_errors(console):
        context = build_context()

    render_agents(console, context.registry)


@agent_app.command("probe")
def probe(
    agent: Annotated[
        str,
        typer.Argument(help="Agent id: claude, codex, cursor, antigravity or fake."),
    ],
) -> None:
    """Check whether an agent's executable is available.

    Runs the configured version query when one is set. A missing ``--version``
    flag or a non-zero exit code is reported, not raised: the agent is still
    usable. Exits 1 when the agent cannot be used at all.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        adapter = context.registry.get(agent)
        result: AgentProbeResult = asyncio.run(adapter.probe())

    render_probe(console, result)

    if not result.available:
        raise typer.Exit(1)
