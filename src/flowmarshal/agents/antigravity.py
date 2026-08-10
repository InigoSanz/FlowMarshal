"""Google Antigravity CLI adapter (``agy``).

The least-known of the four. FlowMarshal claims nothing about it that the
installed binary does not print: capabilities come from ``--help``, and a
capability with no flag behind it stays ``UNSUPPORTED``.

What it reports therefore depends on the machine: ``UNAVAILABLE`` when no CLI
resolves - which can do nothing, not even plan - and otherwise whatever the
markers below actually find in the help text. If a build documents a
workspace-bounded write mode, adding its flag name to
:data:`ANTIGRAVITY_MARKERS` is the entire change needed to make it executable;
until something bounded shows up, implementation waits for the interactive mode
of phase 6 (ADR-0016).

The marker list has not been checked against a real ``agy`` binary. It is a
hypothesis about flag names, and it is written down as one.
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from flowmarshal.agents.managed_base import (
    FlagMarkers,
    ManagedCliAgentAdapter,
    ProbeContext,
    detect_by_markers,
)
from flowmarshal.domain.agents import AgentCapabilities, AgentId
from flowmarshal.domain.capabilities import AgentRuntimeCapabilities, HeadlessSafetyLevel
from flowmarshal.domain.invocation import AgentInvocation, InvocationPurpose
from flowmarshal.domain.managed import OutcomeEvidence

__all__ = ["AntigravityAgentAdapter"]

ANTIGRAVITY_MARKERS = FlagMarkers(
    headless=("--print", "-p", "--non-interactive", "--headless", "--quiet"),
    structured_stream=("--stream-json",),
    structured_json=("--json", "--output-format"),
    resume=("--resume", "--continue"),
    model=("--model", "-m"),
    bounded_write=("--sandbox", "--workspace-write"),
    unbounded_write=("--yolo", "--force", "--danger-full-access"),
    read_only=("--print", "-p", "--read-only"),
)


class AntigravityAgentAdapter(ManagedCliAgentAdapter):
    """Wraps the locally installed and authenticated ``agy`` CLI."""

    AGENT_ID: ClassVar[AgentId] = AgentId.ANTIGRAVITY
    DISPLAY_NAME: ClassVar[str] = "Antigravity"

    #: Declared defaults, overridable via ``agents.antigravity.capabilities``.
    #: Structured output and session resume stay off until a probe finds them.
    DEFAULT_CAPABILITIES: ClassVar[AgentCapabilities] = AgentCapabilities(
        interactive=True,
        managed_execution=True,
        structured_output=False,
        model_selection=True,
        session_resume=False,
        pty_required=True,
    )

    __slots__ = ()

    def detect_capabilities(self, probe: ProbeContext) -> AgentRuntimeCapabilities:
        return detect_by_markers(probe, ANTIGRAVITY_MARKERS)

    def build_execution(
        self,
        *,
        capabilities: AgentRuntimeCapabilities,
        prompt: str,
        workspace: Path,
        timeout_seconds: float,
        model: str | None = None,
        resume_session_id: str | None = None,
    ) -> AgentInvocation:
        self._require_execution_capability(capabilities)

        args = ["--print"]
        if capabilities.structured_output.support.is_supported:
            args.append("--json")
        chosen = self._model_for(capabilities, model)
        if chosen:
            args += ["--model", chosen]
        if resume_session_id and capabilities.session_resume.support.is_supported:
            args += ["--resume", str(resume_session_id)]

        return self._stdin_invocation(
            purpose=InvocationPurpose.EXECUTION,
            args=args,
            prompt=prompt,
            workspace=workspace,
            timeout_seconds=timeout_seconds,
            safety_level=HeadlessSafetyLevel.SAFE_HEADLESS,
            structured=capabilities.structured_output.format,
            expects_session_id=capabilities.session_resume.support.is_supported,
            model=chosen,
            profile="antigravity:print",
        )

    def build_planning(
        self,
        *,
        capabilities: AgentRuntimeCapabilities,
        prompt: str,
        workspace: Path,
        timeout_seconds: float,
        model: str | None = None,
    ) -> AgentInvocation:
        self._require_planning_capability(capabilities)

        args = ["--print"]
        if capabilities.structured_output.support.is_supported:
            args.append("--json")
        chosen = self._model_for(capabilities, model)
        if chosen:
            args += ["--model", chosen]

        return self._stdin_invocation(
            purpose=InvocationPurpose.PLANNING,
            args=args,
            prompt=prompt,
            workspace=workspace,
            timeout_seconds=timeout_seconds,
            safety_level=HeadlessSafetyLevel.READ_ONLY_HEADLESS,
            structured=capabilities.structured_output.format,
            expects_session_id=False,
            model=chosen,
            profile="antigravity:print:read-only",
        )

    def outcome_evidence(self) -> OutcomeEvidence:
        return (
            super()
            .outcome_evidence()
            .merged_with(OutcomeEvidence(auth_patterns=[r"run `?agy login`?"]))
        )
