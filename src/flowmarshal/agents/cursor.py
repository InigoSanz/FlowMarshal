"""Cursor Agent CLI adapter (``agent``).

Two things make this the most conservative of the four adapters.

The **executable name** is not fixed: it ships as ``agent`` in some installs and
``cursor-agent`` in others, so it stays configuration
(``agents.cursor.executable``) rather than a constant.

The **write mode** decides what this adapter can be used for, and it is read from
the installed build, never assumed (ADR-0013). No *bounded* write flag is listed
in :data:`CURSOR_MARKERS`: the ones known for this CLI enable tool use through a
blanket approval rather than a workspace-bounded sandbox, and FlowMarshal does
not pass that kind of flag (ADR-0016).

So what this adapter reports depends entirely on the machine. No CLI resolved:
``UNAVAILABLE``, which can do nothing at all. A build that documents only a
blanket approval: ``READ_ONLY_HEADLESS``, with implementation waiting for phase
6. A build that documents a bounded write mode: adding its flag to
``CURSOR_MARKERS.bounded_write`` is the whole change needed.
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

__all__ = ["CursorAgentAdapter"]

#: Flags this adapter looks for. Candidates, not assumptions: whichever of them
#: the installed build documents is what FlowMarshal will use.
CURSOR_MARKERS = FlagMarkers(
    headless=("--print", "-p", "--non-interactive", "--headless"),
    structured_stream=("--stream-json",),
    structured_json=("--output-format", "--json"),
    resume=("--resume",),
    model=("--model", "-m"),
    # Left empty deliberately: no bounded write flag is known for this CLI. If
    # one appears, adding its name here is the whole change.
    bounded_write=(),
    unbounded_write=("--force", "--yolo", "--auto-approve-all"),
    read_only=("--print", "-p"),
)


class CursorAgentAdapter(ManagedCliAgentAdapter):
    """Wraps the Cursor CLI, under whichever name it was installed."""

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

    __slots__ = ()

    def detect_capabilities(self, probe: ProbeContext) -> AgentRuntimeCapabilities:
        return detect_by_markers(
            probe,
            CURSOR_MARKERS,
            # States the write policy and stops there. What else this agent can
            # do is what the Planning and Structured columns already report, and
            # a note claiming it here would be a second, stale source.
            unbounded_note=(
                "the CLI's non-interactive write mode works by approving every command "
                "rather than by confining writes to the workspace; FlowMarshal will not "
                "enable it, so this agent cannot implement until phase 6"
            ),
        )

    def outcome_evidence(self) -> OutcomeEvidence:
        return (
            super()
            .outcome_evidence()
            .merged_with(
                OutcomeEvidence(
                    auth_patterns=[r"cursor-agent login", r"run `?agent login`?"],
                )
            )
        )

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
        # Refuses unless the probe found a bounded write mode. With the builds
        # seen so far it always refuses, and that is the intended answer.
        self._require_execution_capability(capabilities)

        args = ["--print"]
        if capabilities.structured_output.support.is_supported:
            args += ["--output-format", "json"]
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
            profile="cursor:print",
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
            args += ["--output-format", "json"]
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
            profile="cursor:print:read-only",
        )
