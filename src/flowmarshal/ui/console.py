"""Console construction.

``highlight=False`` keeps Rich from colourising paths and version numbers as if
they were Python literals, which on a Windows console with accented usernames
(``C:\\Users\\I\u00f1igo``) produced more noise than help.
"""

from __future__ import annotations

from rich.console import Console

__all__ = ["build_console"]


def build_console(*, stderr: bool = False) -> Console:
    """Build the console used across the CLI.

    Args:
        stderr: Write to standard error, used for failure messages so that
            piping stdout keeps producing clean data.
    """
    return Console(stderr=stderr, highlight=False, soft_wrap=False)
