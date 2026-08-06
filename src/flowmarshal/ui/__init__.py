"""Terminal presentation. Nothing here performs I/O beyond writing to a console."""

from __future__ import annotations

from flowmarshal.ui.console import build_console
from flowmarshal.ui.tables import (
    render_agents,
    render_configuration,
    render_diagnostics,
    render_init_result,
    render_probe,
)

__all__ = [
    "build_console",
    "render_agents",
    "render_configuration",
    "render_diagnostics",
    "render_init_result",
    "render_probe",
]
