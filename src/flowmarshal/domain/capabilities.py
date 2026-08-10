"""What an installed agent CLI can actually do, as observed rather than assumed.

Phase 1 declared capabilities in configuration. That was enough while nothing
was executed: a wrong declaration only produced a wrong table. From phase 5 a
capability decides whether FlowMarshal launches a process, so it is **probed**
against the CLI that is installed right now (ADR-0013).

The probe is deliberately non-agentive: ``--version`` and ``--help``, nothing
else. It consumes no quota, sends no prompt and reads no credential.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from flowmarshal.domain.clock import UtcDatetime

__all__ = [
    "AgentProbeEvidence",
    "AgentRuntimeCapabilities",
    "CapabilitySupport",
    "HeadlessSafetyLevel",
    "PlanningCapability",
    "ProbeSource",
    "SessionResumeCapability",
    "StructuredOutputCapability",
    "StructuredOutputFormat",
]

#: Evidence is quoted back to the user, so it is bounded and never a full dump.
MAX_EVIDENCE_CHARS = 400


class CapabilitySupport(StrEnum):
    """Whether a capability was found, ruled out, or could not be decided."""

    SUPPORTED = "SUPPORTED"
    UNSUPPORTED = "UNSUPPORTED"
    UNKNOWN = "UNKNOWN"
    """The CLI is installed but did not answer the probe well enough to tell.

    Never treated as SUPPORTED: an unknown capability is one FlowMarshal will
    not build an invocation around.
    """

    @property
    def is_supported(self) -> bool:
        """True only for a positively observed capability."""
        return self is CapabilitySupport.SUPPORTED


class HeadlessSafetyLevel(StrEnum):
    """How far FlowMarshal may drive a CLI without a human at the keyboard.

    The ordering matters: a provider is only allowed to modify code when its
    installed CLI offers a mode bounded to the workspace. If the only way to let
    it write is to disable its protections wholesale, the honest answer is
    ``INTERACTIVE_REQUIRED`` and the wait for phase 6 (ADR-0016).
    """

    SAFE_HEADLESS = "SAFE_HEADLESS"
    """Can edit files non-interactively within a bounded scope."""

    READ_ONLY_HEADLESS = "READ_ONLY_HEADLESS"
    """Can answer non-interactively but must not modify the workspace."""

    INTERACTIVE_REQUIRED = "INTERACTIVE_REQUIRED"
    """Installed, but automating it safely needs a real terminal (phase 6)."""

    UNAVAILABLE = "UNAVAILABLE"
    """Not installed, disabled, or unusable on this machine."""

    @property
    def can_execute(self) -> bool:
        """True when FlowMarshal may run this agent against an assignment."""
        return self is HeadlessSafetyLevel.SAFE_HEADLESS

    @property
    def can_read(self) -> bool:
        """True when FlowMarshal may run this agent for read-only work."""
        return self in {
            HeadlessSafetyLevel.SAFE_HEADLESS,
            HeadlessSafetyLevel.READ_ONLY_HEADLESS,
        }


class StructuredOutputFormat(StrEnum):
    """Shape of the machine-readable output a CLI can emit."""

    NONE = "NONE"
    JSON = "JSON"
    """One JSON document on stdout when the process ends."""

    JSON_STREAM = "JSON_STREAM"
    """One JSON object per line, emitted as work happens."""


class ProbeSource(StrEnum):
    """Where a piece of evidence came from."""

    VERSION = "VERSION"
    HELP = "HELP"
    RESOLUTION = "RESOLUTION"
    """PATH lookup, without running anything."""

    CONFIGURATION = "CONFIGURATION"


class AgentProbeEvidence(BaseModel):
    """Why FlowMarshal concluded what it concluded.

    Quoting the evidence is what makes a capability table auditable: a user who
    disagrees can run the same command and read the same line. Excerpts are
    bounded and contain only CLI help text - never environment, tokens or paths
    outside the resolved executable.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: ProbeSource
    detail: str = Field(default="", max_length=MAX_EVIDENCE_CHARS)
    matched: list[str] = Field(default_factory=list, max_length=32)
    """Flags or tokens found in the output, e.g. ``--output-format``."""


class StructuredOutputCapability(BaseModel):
    """Whether the CLI can be parsed rather than merely read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    support: CapabilitySupport = CapabilitySupport.UNKNOWN
    format: StructuredOutputFormat = StructuredOutputFormat.NONE
    evidence: AgentProbeEvidence | None = None

    @property
    def is_streaming(self) -> bool:
        """True when events arrive while the agent works."""
        return self.support.is_supported and self.format is StructuredOutputFormat.JSON_STREAM


class SessionResumeCapability(BaseModel):
    """Whether a later turn can continue the same provider session."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    support: CapabilitySupport = CapabilitySupport.UNKNOWN
    evidence: AgentProbeEvidence | None = None
    identifier_name: str = ""
    """What the provider calls it: ``session_id``, ``thread_id``, ..."""


class PlanningCapability(BaseModel):
    """Whether the CLI can be asked for a plan under read-only conditions.

    Planning never needs write access, so a provider that can only be automated
    with write permissions is not a planner as far as FlowMarshal is concerned.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    support: CapabilitySupport = CapabilitySupport.UNKNOWN
    evidence: AgentProbeEvidence | None = None


class AgentRuntimeCapabilities(BaseModel):
    """The capability matrix for one agent, as observed on this machine.

    Distinct from :class:`~flowmarshal.domain.agents.AgentCapabilities`, which is
    what the user *declared*. When the two disagree, the probe wins: configuration
    describes intent, the probe describes reality (ADR-0013).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    agent_id: str = Field(min_length=1)
    display_name: str = ""
    executable: str = Field(min_length=1)
    resolved_path: Path | None = None
    version: str | None = None
    installed: bool = False
    enabled: bool = True

    safety_level: HeadlessSafetyLevel = HeadlessSafetyLevel.UNAVAILABLE
    structured_output: StructuredOutputCapability = StructuredOutputCapability()
    session_resume: SessionResumeCapability = SessionResumeCapability()
    planning: PlanningCapability = PlanningCapability()
    model_selection: CapabilitySupport = CapabilitySupport.UNKNOWN

    probed_at: UtcDatetime
    evidence: list[AgentProbeEvidence] = Field(default_factory=list, max_length=16)
    notes: list[str] = Field(default_factory=list, max_length=16)
    """Short explanations shown next to the matrix, e.g. why a level was lowered."""

    @property
    def can_execute(self) -> bool:
        """True when this agent may be launched against an assignment."""
        return self.enabled and self.installed and self.safety_level.can_execute

    @property
    def can_plan(self) -> bool:
        """True when this agent may be asked for a plan."""
        return (
            self.enabled
            and self.installed
            and self.planning.support.is_supported
            and self.safety_level.can_read
        )
