"""Deterministic in-process agent.

``fake`` exists so the orchestration pipeline can be exercised end to end
without launching a real CLI, consuming quota, or requiring authentication. It
touches neither PATH nor the filesystem, which keeps the test suite hermetic.
"""

from __future__ import annotations

from flowmarshal.config.models import AgentSettings
from flowmarshal.domain.agents import (
    AgentAdapter,
    AgentCapabilities,
    AgentDescriptor,
    AgentId,
    AgentProbeResult,
    AgentProbeStatus,
)

__all__ = ["FAKE_AGENT_VERSION", "FakeAgentAdapter"]

FAKE_AGENT_VERSION = "fake-agent 1.0"

#: The fake agent runs in-process, so it never needs a pseudo-console.
FAKE_CAPABILITIES = AgentCapabilities(
    interactive=False,
    managed_execution=True,
    structured_output=True,
    model_selection=False,
    session_resume=False,
    pty_required=False,
)


class FakeAgentAdapter(AgentAdapter):
    """An always-answering agent whose behaviour is fully specified at construction."""

    __slots__ = ("_detail", "_settings", "_status", "_version")

    def __init__(
        self,
        settings: AgentSettings | None = None,
        *,
        status: AgentProbeStatus = AgentProbeStatus.AVAILABLE,
        version: str | None = FAKE_AGENT_VERSION,
        detail: str = "Built-in agent; runs in-process and consumes no quota.",
    ) -> None:
        """
        Args:
            settings: Configuration, if any. Defaults to ``executable="internal"``.
            status: Status to report. Overriding it lets tests simulate an
                unavailable agent without any environment manipulation.
            version: Version string to report.
            detail: Explanatory text shown by ``agent probe``.
        """
        self._settings = settings or AgentSettings(executable="internal", version_args=[])
        self._status = status
        self._version = version
        self._detail = detail

    @property
    def descriptor(self) -> AgentDescriptor:
        return AgentDescriptor(
            agent_id=AgentId.FAKE.value,
            display_name="Fake",
            executable=self._settings.executable,
            enabled=self._settings.enabled,
            model=self._settings.model,
            capabilities=self._settings.capabilities or FAKE_CAPABILITIES,
        )

    async def probe(self) -> AgentProbeResult:
        available = self._status is AgentProbeStatus.AVAILABLE
        return AgentProbeResult(
            agent_id=AgentId.FAKE.value,
            display_name="Fake",
            executable=self._settings.executable,
            status=self._status,
            resolved_path=None,
            version=self._version if available else None,
            exit_code=0 if available else None,
            detail=self._detail,
        )
