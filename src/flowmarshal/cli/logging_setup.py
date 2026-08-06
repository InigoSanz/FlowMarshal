"""Logging configuration for the CLI.

Quiet by default: ``doctor`` already reports what is wrong in its table, and a
stream of WARNING lines about missing tools would bury it. ``--verbose`` turns
on DEBUG with tracebacks, which is what you want when a probe misbehaves.
"""

from __future__ import annotations

import logging

from rich.logging import RichHandler

__all__ = ["configure_logging"]


def configure_logging(*, verbose: bool) -> None:
    """Install a Rich log handler on the ``flowmarshal`` logger."""
    logger = logging.getLogger("flowmarshal")
    logger.setLevel(logging.DEBUG if verbose else logging.ERROR)

    for handler in list(logger.handlers):
        if isinstance(handler, RichHandler):
            logger.removeHandler(handler)

    handler = RichHandler(
        show_time=False,
        show_path=verbose,
        rich_tracebacks=True,
        markup=False,
    )
    handler.setLevel(logging.DEBUG if verbose else logging.ERROR)
    logger.addHandler(handler)
    logger.propagate = False
