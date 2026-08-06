"""Cursor Agent CLI adapter (``agent``)."""

from __future__ import annotations

from typing import ClassVar

from flowmarshal.agents.base import ExternalCliAgentAdapter
from flowmarshal.domain.agents import AgentCapabilities, AgentId

__all__ = ["CursorAgentAdapter"]


class CursorAgentAdapter(ExternalCliAgentAdapter):
    """Wraps the Cursor CLI.

    The executable name is the most volatile part of this integration: it ships
    as ``agent`` in some installs and ``cursor-agent`` in others. That is why it
    is configuration (``agents.cursor.executable``) and not a constant.
    """

    AGENT_ID: ClassVar[AgentId] = AgentId.CURSOR
    DISPLAY_NAME: ClassVar[str] = "Cursor Agent"

    #: Declared defaults, overridable per project via ``agents.cursor.capabilities``.
    DEFAULT_CAPABILITIES: ClassVar[AgentCapabilities] = AgentCapabilities(
        interactive=True,
        managed_execution=True,
        structured_output=True,
        model_selection=True,
        session_resume=True,
        pty_required=True,
    )
