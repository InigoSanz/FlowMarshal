"""Rich renderings for each command's output."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

import yaml
from rich.box import SIMPLE_HEAD
from rich.console import Console
from rich.syntax import Syntax
from rich.table import Table

from flowmarshal.config.loader import LoadedConfiguration
from flowmarshal.config.scaffold import InitResult
from flowmarshal.domain.agents import AgentAdapter, AgentProbeResult
from flowmarshal.domain.diagnostics import CheckResult, CheckStatus

__all__ = [
    "render_agents",
    "render_configuration",
    "render_diagnostics",
    "render_init_result",
    "render_probe",
]

_STATUS_STYLES: dict[CheckStatus, str] = {
    CheckStatus.OK: "bold green",
    CheckStatus.INFO: "cyan",
    CheckStatus.WARNING: "yellow",
    CheckStatus.NOT_FOUND: "red",
    CheckStatus.NOT_INSTALLED: "magenta",
    CheckStatus.ERROR: "bold red",
}


def render_diagnostics(console: Console, results: Sequence[CheckResult]) -> None:
    """Render the ``flowmarshal doctor`` table."""
    table = Table(box=SIMPLE_HEAD, expand=False, pad_edge=False)
    table.add_column("Check", style="bold", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("Detail", overflow="fold")

    for result in results:
        table.add_row(
            result.name,
            f"[{_STATUS_STYLES[result.status]}]{result.status.label}[/]",
            result.detail,
        )

    console.print(table)


def render_agents(console: Console, adapters: Iterable[AgentAdapter]) -> None:
    """Render ``flowmarshal agent list``.

    Deliberately borderless and two-column: this output is meant to be readable
    and greppable from PowerShell, not decorative.
    """
    table = Table(box=None, show_header=False, pad_edge=False, padding=(0, 2, 0, 0))
    table.add_column("agent", style="bold", no_wrap=True)
    table.add_column("executable", overflow="fold")

    for adapter in adapters:
        descriptor = adapter.descriptor
        suffix = "" if descriptor.enabled else "  [yellow](disabled)[/]"
        model = f"  [dim]model={descriptor.model}[/]" if descriptor.model else ""
        table.add_row(descriptor.agent_id, f"executable={descriptor.executable}{model}{suffix}")

    console.print(table)


def render_probe(console: Console, result: AgentProbeResult) -> None:
    """Render ``flowmarshal agent probe <agent>``."""
    table = Table(box=SIMPLE_HEAD, expand=False, pad_edge=False)
    table.add_column("Field", style="bold", no_wrap=True)
    table.add_column("Value", overflow="fold")

    style = "bold green" if result.available else "red"
    table.add_row("Agent", f"{result.display_name} ({result.agent_id})")
    table.add_row("Executable", result.executable)
    table.add_row("Status", f"[{style}]{result.status.value.replace('_', ' ').upper()}[/]")
    if result.resolved_path is not None:
        table.add_row("Resolved path", str(result.resolved_path))
    if result.version:
        table.add_row("Version", result.version)
    if result.exit_code is not None:
        table.add_row("Exit code", str(result.exit_code))
    if result.detail:
        table.add_row("Detail", result.detail)

    console.print(table)


def render_configuration(console: Console, loaded: LoadedConfiguration) -> None:
    """Render ``flowmarshal config show``: the layers, then the merged result."""
    sources = Table(box=SIMPLE_HEAD, expand=False, pad_edge=False)
    sources.add_column("Layer", style="bold", no_wrap=True)
    sources.add_column("Path", overflow="fold")
    sources.add_column("Status", no_wrap=True)

    for source in loaded.sources:
        status = "[green]loaded[/]" if source.exists else "[dim]not present[/]"
        sources.add_row(source.label, str(source.path), status)

    console.print(sources)
    console.print("[bold]Effective configuration[/] [dim](project overrides global)[/]")
    console.print(
        Syntax(
            yaml.safe_dump(
                loaded.config.model_dump(mode="json"),
                sort_keys=False,
                allow_unicode=True,
                default_flow_style=False,
            ),
            "yaml",
            theme="ansi_dark",
            background_color="default",
        )
    )


def render_init_result(console: Console, result: InitResult) -> None:
    """Render ``flowmarshal init``."""
    console.print(f"[bold]{result.directory}[/]")

    for path in result.created:
        console.print(f"  [green]created[/]      {path.name}")
    for path in result.overwritten:
        console.print(f"  [yellow]overwritten[/]  {path.name}")
    for path in result.skipped:
        console.print(f"  [dim]kept[/]         {path.name}")

    if result.skipped:
        console.print(
            f"\n[dim]{len(result.skipped)} existing file(s) were left untouched. "
            f"Use --force to overwrite them.[/]"
        )
    elif not result.changed:
        console.print("\n[dim]Nothing to do.[/]")
