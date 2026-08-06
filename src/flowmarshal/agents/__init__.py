"""Agent adapters and the registry that exposes them to the rest of FlowMarshal."""

from __future__ import annotations

from flowmarshal.agents.antigravity import AntigravityAgentAdapter
from flowmarshal.agents.base import ExecutableResolver, ExternalCliAgentAdapter
from flowmarshal.agents.claude import ClaudeAgentAdapter
from flowmarshal.agents.codex import CodexAgentAdapter
from flowmarshal.agents.cursor import CursorAgentAdapter
from flowmarshal.agents.fake import FakeAgentAdapter
from flowmarshal.agents.registry import AgentRegistry, build_registry

__all__ = [
    "AgentRegistry",
    "AntigravityAgentAdapter",
    "ClaudeAgentAdapter",
    "CodexAgentAdapter",
    "CursorAgentAdapter",
    "ExecutableResolver",
    "ExternalCliAgentAdapter",
    "FakeAgentAdapter",
    "build_registry",
]
