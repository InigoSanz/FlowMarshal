"""FlowMarshal: local supervisor for coding-agent CLIs on Windows.

The package is layered on purpose:

``flowmarshal.domain``
    Pure models and protocols. No I/O, no third-party process handling.
``flowmarshal.processes`` / ``flowmarshal.git`` / ``flowmarshal.config`` / ``flowmarshal.agents``
    Infrastructure implementing the domain protocols.
``flowmarshal.cli`` / ``flowmarshal.ui``
    Presentation. Never touches subprocesses directly.
"""

from __future__ import annotations

import logging
from importlib import metadata

__all__ = ["__version__", "get_version"]

logging.getLogger(__name__).addHandler(logging.NullHandler())


def get_version() -> str:
    """Return the installed distribution version, or a dev fallback."""
    try:
        return metadata.version("flowmarshal")
    except metadata.PackageNotFoundError:  # pragma: no cover - source checkout only
        return "0.0.0+unknown"


__version__ = get_version()
