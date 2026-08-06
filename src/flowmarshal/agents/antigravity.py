"""Google Antigravity CLI adapter (``agy``)."""

from __future__ import annotations

from typing import ClassVar

from flowmarshal.agents.base import ExternalCliAgentAdapter
from flowmarshal.domain.agents import AgentCapabilities, AgentId

__all__ = ["AntigravityAgentAdapter"]


class AntigravityAgentAdapter(ExternalCliAgentAdapter):
    """Wraps the locally installed and authenticated ``agy`` CLI."""

    AGENT_ID: ClassVar[AgentId] = AgentId.ANTIGRAVITY
    DISPLAY_NAME: ClassVar[str] = "Antigravity"

    #: Declared defaults, overridable via ``agents.antigravity.capabilities``.
    #: Structured output and session resume are left off until verified against
    #: the real CLI in phase 5; claiming them here would be a guess.
    DEFAULT_CAPABILITIES: ClassVar[AgentCapabilities] = AgentCapabilities(
        interactive=True,
        managed_execution=True,
        structured_output=False,
        model_selection=True,
        session_resume=False,
        pty_required=True,
    )
