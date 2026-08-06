"""Claude Code adapter (``claude``)."""

from __future__ import annotations

from typing import ClassVar

from flowmarshal.agents.base import ExternalCliAgentAdapter
from flowmarshal.domain.agents import AgentCapabilities, AgentId

__all__ = ["ClaudeAgentAdapter"]


class ClaudeAgentAdapter(ExternalCliAgentAdapter):
    """Wraps the locally installed and authenticated ``claude`` CLI.

    FlowMarshal never touches Anthropic APIs or credentials: it drives the session
    the user already owns.
    """

    AGENT_ID: ClassVar[AgentId] = AgentId.CLAUDE
    DISPLAY_NAME: ClassVar[str] = "Claude"

    #: Declared defaults, overridable per project via ``agents.claude.capabilities``.
    #: They are confirmed against the real CLI in phase 5, not assumed before it.
    DEFAULT_CAPABILITIES: ClassVar[AgentCapabilities] = AgentCapabilities(
        interactive=True,
        managed_execution=True,
        structured_output=True,
        model_selection=True,
        session_resume=True,
        pty_required=True,
    )
