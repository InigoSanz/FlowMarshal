"""``flowmarshal init``."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

import typer

from flowmarshal.cli.context import AppContext, build_context, handled_errors
from flowmarshal.config.scaffold import InitResult, initialize_project
from flowmarshal.ui.console import build_console
from flowmarshal.ui.tables import render_init_result

__all__ = ["init"]


def init(
    force: Annotated[
        bool,
        typer.Option("--force", help="Overwrite files that already exist."),
    ] = False,
) -> None:
    """Create the ``.flowmarshal`` directory for the current repository.

    Writes ``project.yaml``, ``verification.yaml``, ``instructions.md`` and a
    ``.gitignore``. Existing files are kept unless ``--force`` is given.
    """
    console = build_console()

    with handled_errors(console):
        context = build_context()
        target = asyncio.run(_resolve_target(context))
        result: InitResult = initialize_project(
            target,
            force=force,
            base_branch=context.config.project.base_branch,
        )

    render_init_result(console, result)

    if result.created or result.overwritten:
        console.print(
            "\n[dim]Next: review project.yaml and verification.yaml, "
            "then run 'flowmarshal config show'.[/]"
        )


async def _resolve_target(context: AppContext) -> Path:
    """Initialise at the repository root when there is one, else at the cwd.

    Putting ``.flowmarshal`` anywhere but the repository root would make the
    per-agent worktrees of phase 3 resolve their configuration inconsistently.
    """
    root = await context.git.repository_root(context.cwd)
    return root if root is not None else context.cwd
