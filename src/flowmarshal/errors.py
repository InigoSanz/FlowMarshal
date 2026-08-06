"""Exception hierarchy.

Every error carries an actionable message: what failed, where, and what the
user can do about it. The CLI renders ``FlowMarshalError`` without a traceback;
anything else is a bug and is allowed to surface.
"""

from __future__ import annotations

from pathlib import Path

__all__ = [
    "ConfigurationError",
    "FlowMarshalError",
    "ProjectNotInitializedError",
    "UnknownAgentError",
]


class FlowMarshalError(Exception):
    """Base class for every expected FlowMarshal failure."""

    exit_code: int = 2


class ConfigurationError(FlowMarshalError):
    """Raised when a configuration file is unreadable or invalid."""

    def __init__(self, message: str, *, path: Path | None = None) -> None:
        self.path = path
        full = f"{path}: {message}" if path is not None else message
        super().__init__(full)


class UnknownAgentError(FlowMarshalError):
    """Raised when an agent id does not exist in the registry."""

    def __init__(self, agent_id: str, known: tuple[str, ...]) -> None:
        self.agent_id = agent_id
        self.known = known
        super().__init__(
            f"Unknown agent {agent_id!r}. Known agents: {', '.join(known)}. "
            f"Run 'flowmarshal agent list' to see the configured executables."
        )


class ProjectNotInitializedError(FlowMarshalError):
    """Raised when an operation needs a ``.flowmarshal`` directory that is missing."""

    def __init__(self, root: Path) -> None:
        self.root = root
        super().__init__(
            f"No '.flowmarshal' directory found under {root}. Run 'flowmarshal init' first."
        )
