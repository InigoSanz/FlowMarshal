"""OpenAI Codex CLI adapter (``codex``).

Codex exposes a non-interactive subcommand, ``codex exec``, and - unusually
among the four - a first-class sandbox flag. ``--sandbox workspace-write`` is
exactly the bounded write mode FlowMarshal wants: the agent may modify the
working tree it was pointed at and nothing else.

The CLI also offers ``danger-full-access`` and
``--dangerously-bypass-approvals-and-sandbox``. FlowMarshal never passes either
(ADR-0016).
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
from flowmarshal.agents.parsers import CodexJsonlParser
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

__all__ = ["CodexAgentAdapter"]

#: Sandbox that lets the agent write inside the workspace and nowhere else.
WRITE_SANDBOX = "workspace-write"

#: Sandbox used for planning: the agent may look, not touch.
READ_SANDBOX = "read-only"

#: Reads the prompt from standard input.
STDIN_PROMPT = "-"


class CodexAgentAdapter(ManagedCliAgentAdapter):
    """Wraps the locally installed and authenticated ``codex`` CLI."""

    AGENT_ID: ClassVar[AgentId] = AgentId.CODEX
    DISPLAY_NAME: ClassVar[str] = "Codex"

    DEFAULT_CAPABILITIES: ClassVar[AgentCapabilities] = AgentCapabilities(
        interactive=True,
        managed_execution=True,
        structured_output=True,
        model_selection=True,
        session_resume=True,
        pty_required=True,
    )

    #: ``codex --help`` lists subcommands; the flags live under ``codex exec``.
    HELP_ARGS: ClassVar[tuple[str, ...]] = ("exec", "--help")

    __slots__ = ()

    # -- capabilities ---------------------------------------------------- #

    def detect_capabilities(self, probe: ProbeContext) -> AgentRuntimeCapabilities:
        help_text = probe.help_text
        sandboxes = option_choices(help_text, "--sandbox")
        has_json = has_flag(help_text, "--json")

        notes: list[str] = []
        collected = [evidence(ProbeSource.VERSION, probe.version or "no version reported")]

        if WRITE_SANDBOX in sandboxes:
            safety = HeadlessSafetyLevel.SAFE_HEADLESS
            collected.append(
                evidence(
                    ProbeSource.HELP,
                    f"--sandbox offers {WRITE_SANDBOX}, which confines writes to the workspace",
                    ("--sandbox", WRITE_SANDBOX),
                )
            )
        elif READ_SANDBOX in sandboxes:
            safety = HeadlessSafetyLevel.READ_ONLY_HEADLESS
            notes.append(
                f"--sandbox offers {READ_SANDBOX} but not {WRITE_SANDBOX}; the agent can be "
                f"asked questions but not asked to change files"
            )
        elif help_text:
            safety = HeadlessSafetyLevel.INTERACTIVE_REQUIRED
            notes.append(
                "no sandbox mode was found, and FlowMarshal will not run this CLI unbounded"
            )
        else:  # pragma: no cover - handled by the caller when help is missing
            safety = HeadlessSafetyLevel.INTERACTIVE_REQUIRED

        structured = (
            StructuredOutputCapability(
                support=CapabilitySupport.SUPPORTED,
                format=StructuredOutputFormat.JSON_STREAM,
                evidence=evidence(
                    ProbeSource.HELP, "--json prints events to stdout as JSONL", ("--json",)
                ),
            )
            if has_json
            else StructuredOutputCapability(
                support=CapabilitySupport.UNSUPPORTED if help_text else CapabilitySupport.UNKNOWN
            )
        )

        can_resume = "resume" in help_text
        resume = SessionResumeCapability(
            support=(CapabilitySupport.SUPPORTED if can_resume else CapabilitySupport.UNSUPPORTED),
            identifier_name="session_id",
            evidence=evidence(
                ProbeSource.HELP,
                (
                    "'codex exec resume' continues a previous session"
                    if can_resume
                    else "no resume subcommand was found"
                ),
            ),
        )

        can_plan = READ_SANDBOX in sandboxes
        planning = PlanningCapability(
            support=(CapabilitySupport.SUPPORTED if can_plan else CapabilitySupport.UNSUPPORTED),
            evidence=evidence(
                ProbeSource.HELP,
                (
                    f"--sandbox {READ_SANDBOX} allows a planning turn that cannot write"
                    if can_plan
                    else "no read-only sandbox was found, so planning is not offered"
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
        if capabilities.structured_output.support.is_supported:
            return CodexJsonlParser()
        return super().parser(capabilities)

    def outcome_evidence(self) -> OutcomeEvidence:
        return (
            super()
            .outcome_evidence()
            .merged_with(
                OutcomeEvidence(
                    quota_patterns=[
                        r"you've (?:hit|reached) your usage limit",
                        r"insufficient_quota",
                    ],
                    auth_patterns=[
                        r"run `?codex login`?",
                        r"not signed in",
                    ],
                    permission_patterns=[
                        r"sandbox denied",
                        r"approval required",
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

        resuming = bool(resume_session_id) and capabilities.session_resume.support.is_supported
        args = ["exec"]
        if resuming:
            args += ["resume", str(resume_session_id)]

        if capabilities.structured_output.support.is_supported:
            args.append("--json")
        args += ["--sandbox", WRITE_SANDBOX, "--cd", str(workspace)]

        chosen = self._model_for(capabilities, model)
        if chosen:
            args += ["--model", chosen]

        # A bare "-" tells codex to read the prompt from stdin.
        args.append(STDIN_PROMPT)

        return self._stdin_invocation(
            purpose=InvocationPurpose.EXECUTION,
            args=args,
            prompt=prompt,
            workspace=workspace,
            timeout_seconds=timeout_seconds,
            safety_level=HeadlessSafetyLevel.SAFE_HEADLESS,
            structured=capabilities.structured_output.format,
            expects_session_id=capabilities.structured_output.support.is_supported,
            model=chosen,
            profile=f"codex:exec:{WRITE_SANDBOX}"
            + (":resume" if resuming else "")
            + (":json" if capabilities.structured_output.support.is_supported else ""),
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

        args = ["exec"]
        if capabilities.structured_output.support.is_supported:
            args.append("--json")
        args += ["--sandbox", READ_SANDBOX, "--cd", str(workspace)]

        chosen = self._model_for(capabilities, model)
        if chosen:
            args += ["--model", chosen]
        args.append(STDIN_PROMPT)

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
            profile=f"codex:exec:{READ_SANDBOX}",
        )
