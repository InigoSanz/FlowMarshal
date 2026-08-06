"""Agent contracts.

Phase 1 only needs metadata plus a diagnostic probe. Session handling
(``start``/``checkpoint``/``cancel``) arrives in phases 2 and 5, so it is not
declared here: an unimplemented method is worse than an absent one.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict

__all__ = [
    "AgentAdapter",
    "AgentCapabilities",
    "AgentDescriptor",
    "AgentId",
    "AgentProbeResult",
    "AgentProbeStatus",
]


class AgentId(StrEnum):
    """Stable identifiers used in configuration files and on the CLI."""

    CLAUDE = "claude"
    CODEX = "codex"
    CURSOR = "cursor"
    ANTIGRAVITY = "antigravity"
    FAKE = "fake"


class AgentCapabilities(BaseModel):
    """What an agent CLI can do, as configured rather than as guessed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    interactive: bool = False
    """Exposes a full-screen interactive session."""

    managed_execution: bool = False
    """Can run a prompt non-interactively and exit."""

    structured_output: bool = False
    """Can emit machine-readable output (JSON/JSONL)."""

    model_selection: bool = False
    """Accepts an explicit model name."""

    session_resume: bool = False
    """Can resume a previous session by id."""

    pty_required: bool = False
    """Needs a pseudo-console for its interactive mode (see docs/pty-host.md)."""


class AgentProbeStatus(StrEnum):
    """Result of checking whether an agent can be used right now."""

    AVAILABLE = "available"
    NOT_FOUND = "not_found"
    DISABLED = "disabled"
    ERROR = "error"


class AgentDescriptor(BaseModel):
    """Serializable identity card for an agent, shown by ``flowmarshal agent list``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    agent_id: str
    display_name: str
    executable: str
    enabled: bool = True
    model: str | None = None
    capabilities: AgentCapabilities = AgentCapabilities()


class AgentProbeResult(BaseModel):
    """Outcome of ``flowmarshal agent probe <agent>``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    agent_id: str
    display_name: str
    executable: str
    status: AgentProbeStatus
    resolved_path: Path | None = None
    version: str | None = None
    exit_code: int | None = None
    detail: str = ""

    @property
    def available(self) -> bool:
        """True when the agent could be launched."""
        return self.status is AgentProbeStatus.AVAILABLE


class AgentAdapter(ABC):
    """Base class every agent integration implements.

    Adapters own the knowledge specific to one CLI (executable name, version
    flag, capabilities). Everything else in FlowMarshal works against this type,
    so no orchestration code ever hardcodes ``claude`` or ``codex``.
    """

    __slots__ = ()

    @property
    @abstractmethod
    def descriptor(self) -> AgentDescriptor:
        """Static metadata for this agent."""

    @property
    def agent_id(self) -> str:
        """Stable identifier, e.g. ``"cursor"``."""
        return self.descriptor.agent_id

    @property
    def display_name(self) -> str:
        """Human-facing label, e.g. ``"Cursor Agent"``."""
        return self.descriptor.display_name

    @property
    def executable(self) -> str:
        """Configured executable name or path, e.g. ``"agent"``."""
        return self.descriptor.executable

    @property
    def enabled(self) -> bool:
        """Whether the user has enabled this agent in configuration."""
        return self.descriptor.enabled

    @abstractmethod
    async def probe(self) -> AgentProbeResult:
        """Check availability without starting a session.

        Must never raise for an absent executable, a missing ``--version``
        flag, or a non-zero exit code.
        """
