"""OpenAI Codex CLI adapter (``codex``)."""

from __future__ import annotations

from typing import ClassVar

from flowmarshal.agents.base import ExternalCliAgentAdapter
from flowmarshal.domain.agents import AgentCapabilities, AgentId

__all__ = ["CodexAgentAdapter"]


class CodexAgentAdapter(ExternalCliAgentAdapter):
    """Wraps the locally installed and authenticated ``codex`` CLI."""

    AGENT_ID: ClassVar[AgentId] = AgentId.CODEX
    DISPLAY_NAME: ClassVar[str] = "Codex"

    #: Declared defaults, overridable per project via ``agents.codex.capabilities``.
    DEFAULT_CAPABILITIES: ClassVar[AgentCapabilities] = AgentCapabilities(
        interactive=True,
        managed_execution=True,
        structured_output=True,
        model_selection=True,
        session_resume=True,
        pty_required=True,
    )
