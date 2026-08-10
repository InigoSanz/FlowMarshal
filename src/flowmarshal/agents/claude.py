"""Claude Code adapter (``claude``).

FlowMarshal never touches Anthropic APIs or credentials: it drives the session
the user already owns, through the CLI they already installed.

The write mode used here is ``--permission-mode acceptEdits``, which accepts file
edits inside the working directory while leaving the rest of Claude's permission
system in place. The CLI also offers ``bypassPermissions``, which turns that
system off; FlowMarshal never passes it (ADR-0016).
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from flowmarshal.agents.managed_base import (
    ManagedCliAgentAdapter,
    ProbeContext,
    evidence,
    has_flag,
    option_choices,
)
from flowmarshal.agents.parsers import ClaudeStreamParser
from flowmarshal.domain.agent_events import AgentStreamParser
from flowmarshal.domain.agents import AgentCapabilities, AgentId
from flowmarshal.domain.capabilities import (
    AgentRuntimeCapabilities,
    CapabilitySupport,
    HeadlessSafetyLevel,
    PlanningCapability,
    ProbeSource,
    SessionResumeCapability,
    StructuredOutputCapability,
    StructuredOutputFormat,
)
from flowmarshal.domain.invocation import AgentInvocation, InvocationPurpose
from flowmarshal.domain.managed import OutcomeEvidence

__all__ = ["ClaudeAgentAdapter"]

#: Bounded write mode: edits are accepted, the permission system stays on.
WRITE_PERMISSION_MODE = "acceptEdits"

#: Read-only mode used for planning. Claude may explore, not modify.
PLAN_PERMISSION_MODE = "plan"


class ClaudeAgentAdapter(ManagedCliAgentAdapter):
    """Wraps the locally installed and authenticated ``claude`` CLI."""

    AGENT_ID: ClassVar[AgentId] = AgentId.CLAUDE
    DISPLAY_NAME: ClassVar[str] = "Claude"

    #: Declared defaults, overridable per project via ``agents.claude.capabilities``.
    #: What is actually used comes from :meth:`probe_runtime`, not from here.
    DEFAULT_CAPABILITIES: ClassVar[AgentCapabilities] = AgentCapabilities(
        interactive=True,
        managed_execution=True,
        structured_output=True,
        model_selection=True,
        session_resume=True,
        pty_required=True,
    )

    __slots__ = ()

    # -- capabilities ---------------------------------------------------- #

    def detect_capabilities(self, probe: ProbeContext) -> AgentRuntimeCapabilities:
        help_text = probe.help_text
        prints = has_flag(help_text, "--print") or has_flag(help_text, "-p")
        modes = option_choices(help_text, "--permission-mode")
        formats = option_choices(help_text, "--output-format")

        notes: list[str] = []
        collected = [
            evidence(
                ProbeSource.VERSION,
                probe.version or "no version reported",
            )
        ]

        if not prints:
            notes.append("no non-interactive --print mode was found")
            safety = HeadlessSafetyLevel.INTERACTIVE_REQUIRED
        elif WRITE_PERMISSION_MODE in modes:
            safety = HeadlessSafetyLevel.SAFE_HEADLESS
            collected.append(
                evidence(
                    ProbeSource.HELP,
                    f"--permission-mode offers {WRITE_PERMISSION_MODE}, which accepts edits "
                    f"without disabling the permission system",
                    ("--print", "--permission-mode", WRITE_PERMISSION_MODE),
                )
            )
        else:
            safety = HeadlessSafetyLevel.READ_ONLY_HEADLESS
            notes.append(
                f"--print works but --permission-mode does not offer {WRITE_PERMISSION_MODE}; "
                f"FlowMarshal will not use a bypass flag to make it writable"
            )

        structured = StructuredOutputCapability()
        if "stream-json" in formats:
            structured = StructuredOutputCapability(
                support=CapabilitySupport.SUPPORTED,
                format=StructuredOutputFormat.JSON_STREAM,
                evidence=evidence(
                    ProbeSource.HELP,
                    "--output-format offers stream-json",
                    ("--output-format", "stream-json"),
                ),
            )
        elif "json" in formats:
            structured = StructuredOutputCapability(
                support=CapabilitySupport.SUPPORTED,
                format=StructuredOutputFormat.JSON,
                evidence=evidence(ProbeSource.HELP, "--output-format offers json"),
            )
        elif help_text:
            structured = StructuredOutputCapability(support=CapabilitySupport.UNSUPPORTED)

        resume = SessionResumeCapability(
            support=(
                CapabilitySupport.SUPPORTED
                if has_flag(help_text, "--resume")
                else CapabilitySupport.UNSUPPORTED
            ),
            identifier_name="session_id",
            evidence=evidence(ProbeSource.HELP, "--resume accepts a session id"),
        )

        can_plan = prints and PLAN_PERMISSION_MODE in modes
        planning = PlanningCapability(
            support=(CapabilitySupport.SUPPORTED if can_plan else CapabilitySupport.UNSUPPORTED),
            evidence=evidence(
                ProbeSource.HELP,
                (
                    f"--permission-mode offers {PLAN_PERMISSION_MODE}, a read-only mode"
                    if can_plan
                    else "no read-only mode was found, so planning is not offered"
                ),
            ),
        )

        return probe.capabilities(
            safety_level=safety,
            structured_output=structured,
            session_resume=resume,
            planning=planning,
            model_selection=(
                CapabilitySupport.SUPPORTED
                if has_flag(help_text, "--model")
                else CapabilitySupport.UNSUPPORTED
            ),
            evidence=collected,
            notes=notes,
        )

    def parser(self, capabilities: AgentRuntimeCapabilities) -> AgentStreamParser:
        if capabilities.structured_output.is_streaming:
            return ClaudeStreamParser()
        return super().parser(capabilities)

    def outcome_evidence(self) -> OutcomeEvidence:
        return (
            super()
            .outcome_evidence()
            .merged_with(
                OutcomeEvidence(
                    quota_patterns=[
                        r"claude ai usage limit reached",
                        r"upgrade to (?:pro|max)",
                    ],
                    auth_patterns=[
                        r"invalid api key",
                        r"run /login",
                        r"credit balance is too low",
                    ],
                    permission_patterns=[
                        r"permission to use .* was denied",
                        r"requested permissions? .* rejected",
                    ],
                )
            )
        )

    # -- invocations ------------------------------------------------------ #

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

        args = ["--print", "--permission-mode", WRITE_PERMISSION_MODE]
        structured = capabilities.structured_output
        if structured.is_streaming:
            # stream-json needs --verbose to emit anything beyond the result.
            args += ["--output-format", "stream-json", "--verbose"]
        elif structured.support.is_supported:
            args += ["--output-format", "json"]

        chosen = self._model_for(capabilities, model)
        if chosen:
            args += ["--model", chosen]

        resuming = bool(resume_session_id) and capabilities.session_resume.support.is_supported
        if resuming:
            args += ["--resume", str(resume_session_id)]

        return self._stdin_invocation(
            purpose=InvocationPurpose.EXECUTION,
            args=args,
            prompt=prompt,
            workspace=workspace,
            timeout_seconds=timeout_seconds,
            safety_level=HeadlessSafetyLevel.SAFE_HEADLESS,
            structured=structured.format,
            expects_session_id=structured.support.is_supported,
            model=chosen,
            profile=f"claude:print:{WRITE_PERMISSION_MODE}:{structured.format.value.lower()}",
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

        args = ["--print", "--permission-mode", PLAN_PERMISSION_MODE]
        if capabilities.structured_output.support.is_supported:
            # A single JSON document: a plan is one answer, not a transcript.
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
            structured=(
                StructuredOutputFormat.JSON
                if capabilities.structured_output.support.is_supported
                else StructuredOutputFormat.NONE
            ),
            expects_session_id=False,
            model=chosen,
            profile=f"claude:print:{PLAN_PERMISSION_MODE}:json",
        )
