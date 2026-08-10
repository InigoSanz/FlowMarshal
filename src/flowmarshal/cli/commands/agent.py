"""``flowmarshal agent``."""

from __future__ import annotations

import asyncio
from typing import Annotated

import typer

from flowmarshal.cli.context import AppContext, build_context, handled_errors
from flowmarshal.domain.agents import AgentProbeResult
from flowmarshal.domain.capabilities import AgentRuntimeCapabilities
from flowmarshal.ui.console import build_console
from flowmarshal.ui.execution_tables import render_capability_matrix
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
        str | None,
        typer.Argument(help="Agent id: claude, codex, cursor, antigravity or fake."),
    ] = None,
    capabilities: Annotated[
        bool,
        typer.Option("--capabilities", "-c", help="Show the observed capability matrix."),
    ] = False,
    verbose_evidence: Annotated[
        bool,
        typer.Option("--evidence", help="Quote the help output each conclusion came from."),
    ] = False,
) -> None:
    """Check what an agent's CLI is, and what it can actually do.

    Without arguments, shows the capability matrix for every agent driven as an
    external process. With an agent id, probes that one.

    Everything here is non-agentive: ``--version`` and ``--help`` only. No prompt
    is sent, no quota is consumed, and no credential is read. What the matrix
    reports comes from the installed binary, not from configuration - when the
    two disagree, the probe wins.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()

        if agent is None or capabilities:
            matrix = asyncio.run(
                context.capabilities.probe_all() if agent is None else _one(context, agent)
            )
            render_capability_matrix(console, matrix, verbose=verbose_evidence)
            return

        adapter = context.registry.get(agent)
        result: AgentProbeResult = asyncio.run(adapter.probe())

    render_probe(console, result)

    if not result.available:
        raise typer.Exit(1)


async def _one(context: AppContext, agent_id: str) -> tuple[AgentRuntimeCapabilities, ...]:
    """Probe a single agent and return it as a one-row matrix."""
    return (await context.capabilities.probe(agent_id),)
