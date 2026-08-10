"""Shared machinery for adapters FlowMarshal drives as external processes.

Everything here is provider-agnostic: probing ``--version`` and ``--help``,
reading flags out of help text, bounding a prompt, and refusing to emit a flag
that would disarm the CLI. What each provider *does* with that lives in its own
module, because that is precisely where they differ.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from flowmarshal.agents.base import ExternalCliAgentAdapter
from flowmarshal.agents.parsers import TextStreamParser
from flowmarshal.agents.safety import assert_no_forbidden_flags
from flowmarshal.domain.agent_events import AgentStreamParser
from flowmarshal.domain.capabilities import (
    MAX_EVIDENCE_CHARS,
    AgentProbeEvidence,
    AgentRuntimeCapabilities,
    CapabilitySupport,
    HeadlessSafetyLevel,
    PlanningCapability,
    ProbeSource,
    SessionResumeCapability,
    StructuredOutputCapability,
    StructuredOutputFormat,
)
from flowmarshal.domain.clock import UtcDatetime
from flowmarshal.domain.invocation import (
    MAX_ARGUMENT_PROMPT_CHARS,
    AgentInvocation,
    InvocationPurpose,
    PromptDelivery,
)
from flowmarshal.domain.managed import ManagedAgentAdapter, OutcomeEvidence
from flowmarshal.domain.planning import (
    PlanningAgentAdapter,
    PlanningRequest,
    PlanningResponse,
)
from flowmarshal.domain.process import ProcessOutcome, ProcessRequest, ProcessResult
from flowmarshal.errors import (
    AgentCannotPlanError,
    AgentNotSafeForHeadlessError,
    PlanningError,
    PromptTooLargeError,
)
from flowmarshal.planning.prompt import (
    extract_plan_document,
    render_correction_prompt,
    render_planning_prompt,
)

__all__ = [
    "FlagMarkers",
    "ManagedCliAgentAdapter",
    "ProbeContext",
    "detect_by_markers",
    "has_flag",
    "option_choices",
]

logger = logging.getLogger(__name__)

#: Help output is quoted back to the user, so it is bounded before being kept.
MAX_HELP_CHARS = 200_000


def has_flag(help_text: str, flag: str) -> bool:
    """Whether a CLI's help mentions a flag, as a whole word.

    Word-boundary matching matters: ``--print`` must not be found inside
    ``--print-config``, or FlowMarshal would build an invocation around a flag
    that does not exist.
    """
    if not help_text:
        return False
    pattern = rf"(?<![\w-]){re.escape(flag)}(?![\w-])"
    return bool(re.search(pattern, help_text))


def option_choices(help_text: str, flag: str) -> tuple[str, ...]:
    """Values a flag documents, from either common help layout.

    Handles ``[possible values: a, b]`` (clap) and ``(choices: "a", "b")``
    (commander), which is what the CLIs FlowMarshal targets actually print.
    """
    if not has_flag(help_text, flag):
        return ()

    # Every occurrence is tried, not just the first. A CLI's help mentions a
    # flag inside *other* flags' descriptions ("only works with --print and
    # --output-format=stream-json") long before it documents the option itself,
    # and reading the window around the wrong mention finds no values at all.
    for match in re.finditer(re.escape(flag), help_text):
        window = help_text[match.start() : match.start() + 800]

        # Both layouts wrap across lines on a narrow terminal, so the value list
        # is read up to its closing delimiter rather than to the end of a line.
        for pattern in (
            r"possible values:\s*([^\]]+)",
            r"choices:\s*([^)]+)",
        ):
            found = re.search(pattern, window, re.IGNORECASE)
            if found:
                return tuple(re.findall(r"[\w.-]+", found.group(1)))
    return ()


def evidence(source: ProbeSource, detail: str, matched: Sequence[str] = ()) -> AgentProbeEvidence:
    """Bounded, quotable evidence for a capability decision."""
    return AgentProbeEvidence(
        source=source,
        detail=detail[:MAX_EVIDENCE_CHARS],
        matched=list(matched)[:32],
    )


@dataclass(frozen=True, slots=True)
class ProbeContext:
    """What a probe observed, before any provider-specific interpretation."""

    agent_id: str
    display_name: str
    executable: str
    enabled: bool
    probed_at: UtcDatetime
    resolved_path: Path
    version: str | None
    help_text: str

    def capabilities(self, **overrides: object) -> AgentRuntimeCapabilities:
        """Build the matrix, filling in everything the probe already knows."""
        values: dict[str, object] = {
            "agent_id": self.agent_id,
            "display_name": self.display_name,
            "executable": self.executable,
            "enabled": self.enabled,
            "probed_at": self.probed_at,
            "resolved_path": self.resolved_path,
            "version": self.version,
            "installed": True,
        }
        values.update(overrides)
        return AgentRuntimeCapabilities.model_validate(values)


@dataclass(frozen=True, slots=True)
class FlagMarkers:
    """Flags whose presence in help text implies a capability.

    Data rather than code, because for a CLI FlowMarshal cannot inspect on this
    machine, a declarative list of candidate flag names is both easier to audit
    and easier to correct than a branchy detection routine.
    """

    headless: tuple[str, ...] = ()
    structured_stream: tuple[str, ...] = ()
    structured_json: tuple[str, ...] = ()
    resume: tuple[str, ...] = ()
    model: tuple[str, ...] = ()
    bounded_write: tuple[str, ...] = ()
    """Flags that would confine writes to the workspace. Only these earn
    ``SAFE_HEADLESS``."""

    unbounded_write: tuple[str, ...] = ()
    """Flags that enable writing by switching approvals off. Never used."""

    read_only: tuple[str, ...] = ()


def detect_by_markers(
    probe: ProbeContext, markers: FlagMarkers, *, unbounded_note: str = ""
) -> AgentRuntimeCapabilities:
    """Derive a capability matrix from flags found in help text.

    The conservative path, used for CLIs whose automation surface FlowMarshal
    cannot confirm: a capability is claimed only when a flag documenting it is
    actually present, and a write mode is claimed only when it is *bounded*.
    """
    help_text = probe.help_text

    def found(flags: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(flag for flag in flags if has_flag(help_text, flag))

    headless = found(markers.headless)
    bounded = found(markers.bounded_write)
    unbounded = found(markers.unbounded_write)
    read_only = found(markers.read_only)
    streaming = found(markers.structured_stream)
    single_json = found(markers.structured_json)
    resume = found(markers.resume)
    model = found(markers.model)

    notes: list[str] = []
    collected = [evidence(ProbeSource.VERSION, probe.version or "no version reported")]

    if not headless:
        safety = HeadlessSafetyLevel.INTERACTIVE_REQUIRED
        notes.append("no non-interactive mode was found in --help")
    elif bounded:
        safety = HeadlessSafetyLevel.SAFE_HEADLESS
        collected.append(
            evidence(ProbeSource.HELP, f"bounded write mode via {', '.join(bounded)}", bounded)
        )
    else:
        safety = HeadlessSafetyLevel.READ_ONLY_HEADLESS
        if unbounded:
            notes.append(
                unbounded_note
                or (
                    f"the only write mode found ({', '.join(unbounded)}) works by switching "
                    f"approvals off, which FlowMarshal does not do"
                )
            )
        else:
            notes.append("a non-interactive mode was found, but no bounded write mode")

    if streaming:
        structured = StructuredOutputCapability(
            support=CapabilitySupport.SUPPORTED,
            format=StructuredOutputFormat.JSON_STREAM,
            evidence=evidence(ProbeSource.HELP, f"streaming output via {streaming[0]}", streaming),
        )
    elif single_json:
        structured = StructuredOutputCapability(
            support=CapabilitySupport.SUPPORTED,
            format=StructuredOutputFormat.JSON,
            evidence=evidence(ProbeSource.HELP, f"JSON output via {single_json[0]}", single_json),
        )
    else:
        structured = StructuredOutputCapability(
            support=CapabilitySupport.UNSUPPORTED if help_text else CapabilitySupport.UNKNOWN
        )

    can_plan = bool(headless) and bool(
        read_only or safety is HeadlessSafetyLevel.READ_ONLY_HEADLESS
    )
    return probe.capabilities(
        safety_level=safety,
        structured_output=structured,
        session_resume=SessionResumeCapability(
            support=(CapabilitySupport.SUPPORTED if resume else CapabilitySupport.UNSUPPORTED),
            evidence=evidence(
                ProbeSource.HELP,
                f"resume via {resume[0]}" if resume else "no resume flag was found",
            ),
        ),
        planning=PlanningCapability(
            support=CapabilitySupport.SUPPORTED if can_plan else CapabilitySupport.UNSUPPORTED,
            evidence=evidence(
                ProbeSource.HELP,
                (
                    "a non-interactive read-only turn is possible"
                    if can_plan
                    else "no read-only non-interactive mode was found"
                ),
            ),
        ),
        model_selection=(CapabilitySupport.SUPPORTED if model else CapabilitySupport.UNSUPPORTED),
        evidence=collected,
        notes=notes,
    )


class ManagedCliAgentAdapter(ExternalCliAgentAdapter, ManagedAgentAdapter, PlanningAgentAdapter):
    """Base for the four real provider adapters.

    Adds runtime probing, invocation building and planning to the phase 1
    surface. The phase 1 behaviour is untouched: ``agent list`` and ``doctor``
    keep working exactly as before, including for a CLI that turns out not to be
    automatable at all.

    Planning is implemented here rather than in each provider because the prompt,
    the schema and the single correction turn are identical everywhere; only the
    invocation differs, and that already comes from the provider.
    """

    #: Arguments used to read the CLI's capabilities. Non-agentive by
    #: construction: help text costs nothing and sends no prompt.
    HELP_ARGS: ClassVar[tuple[str, ...]] = ("--help",)

    __slots__ = ()

    # -- probing --------------------------------------------------------- #

    async def probe_runtime(self, *, now: UtcDatetime) -> AgentRuntimeCapabilities:
        """Observe what the installed CLI can do.

        Never raises: an absent CLI, a hung ``--help`` and a CLI that answers in
        an unexpected way all produce a capability matrix, because ``agent probe``
        exists to report exactly those situations.
        """
        settings = self._settings
        unavailable = {
            "agent_id": self.AGENT_ID.value,
            "display_name": self.DISPLAY_NAME,
            "executable": settings.executable,
            "enabled": settings.enabled,
            "probed_at": now,
            "installed": False,
            "safety_level": HeadlessSafetyLevel.UNAVAILABLE,
        }

        if not settings.enabled:
            return AgentRuntimeCapabilities.model_validate(
                {
                    **unavailable,
                    "notes": ["disabled in configuration"],
                    "evidence": [
                        evidence(
                            ProbeSource.CONFIGURATION,
                            f"agents.{self.AGENT_ID.value}.enabled is false",
                        )
                    ],
                }
            )

        resolved = self._resolver(settings.executable)
        if resolved is None:
            return AgentRuntimeCapabilities.model_validate(
                {
                    **unavailable,
                    "notes": [f"{settings.executable!r} is not on PATH"],
                    "evidence": [
                        evidence(
                            ProbeSource.RESOLUTION,
                            f"{settings.executable!r} could not be resolved on PATH",
                        )
                    ],
                }
            )

        version_result = await self._run_probe(settings.version_args)
        help_result = await self._run_probe(self.HELP_ARGS)
        help_text = _usable_output(help_result)

        capabilities = self.detect_capabilities(
            ProbeContext(
                agent_id=self.AGENT_ID.value,
                display_name=self.DISPLAY_NAME,
                executable=settings.executable,
                enabled=settings.enabled,
                probed_at=now,
                resolved_path=resolved.path,
                version=_version_of(version_result),
                help_text=help_text,
            )
        )

        if not help_text:
            # Without help output nothing can be concluded, and "unknown" must
            # never be optimistic: an unautomatable CLI is better than a wrong
            # guess about what a flag does.
            return capabilities.model_copy(
                update={
                    "safety_level": HeadlessSafetyLevel.INTERACTIVE_REQUIRED,
                    "notes": [
                        *capabilities.notes,
                        "the CLI did not produce usable --help output, so no capability "
                        "could be confirmed",
                    ],
                }
            )
        return capabilities

    def detect_capabilities(self, probe: ProbeContext) -> AgentRuntimeCapabilities:
        """Decide what this CLI supports. Implemented per provider."""
        raise NotImplementedError

    async def _run_probe(self, arguments: Sequence[str]) -> ProcessResult | None:
        """Run one non-agentive probe command, tolerating every failure."""
        if not arguments:
            return None
        return await self._runner.run(
            ProcessRequest(
                command=[self._settings.executable, *arguments],
                timeout_seconds=self._settings.probe_timeout_seconds,
            )
        )

    # -- parsing and classification -------------------------------------- #

    def parser(self, capabilities: AgentRuntimeCapabilities) -> AgentStreamParser:  # noqa: ARG002
        """Default to plain text; providers with structure override this."""
        return TextStreamParser()

    def outcome_evidence(self) -> OutcomeEvidence:
        """Patterns shared by every provider, extended per adapter."""
        return OutcomeEvidence(
            quota_patterns=[
                r"usage limit",
                r"rate limit",
                r"quota (?:exceeded|exhausted|reached)",
                r"too many requests",
                r"\b429\b",
                r"limite de uso",
            ],
            auth_patterns=[
                r"not (?:logged in|authenticated)",
                r"please (?:log ?in|sign ?in)",
                r"authentication (?:failed|required)",
                r"invalid (?:api key|credentials|token)",
                r"\b401\b",
                r"inicia sesion",
            ],
            permission_patterns=[
                r"permission denied",
                r"requires approval",
                r"not permitted",
                r"operation not allowed",
            ],
            needs_input_patterns=[],
        )

    # -- invocation helpers ---------------------------------------------- #

    # -- planning (the phase 4 contract, now with real CLIs) -------------- #

    async def propose_plan(self, request: PlanningRequest) -> PlanningResponse:
        """Ask this CLI for a plan, in a read-only turn.

        One correction is allowed when the CLI answered cleanly but the document
        did not validate. Nothing is retried after a quota, an auth failure or a
        timeout: those failed for a reason that asking again will not change,
        and asking again spends the user's quota to find that out.

        Raises:
            AgentCannotPlanError: The probe found no read-only headless mode.
            PlanningError: The CLI failed, or gave no valid document.
        """
        capabilities = await self.probe_runtime(now=self._clock.now())
        self._require_planning_capability(capabilities)

        prompt = render_planning_prompt(request)
        answer, invocation = await self._planning_turn(capabilities, request, prompt)

        try:
            document = extract_plan_document(answer, task_id=request.task_id)
        except ValueError as first_error:
            attempts = max(0, self._settings.planning_retry_attempts)
            if attempts < 1:
                raise PlanningError(
                    f"Agent {self.AGENT_ID.value!r} did not return a valid plan:\n{first_error}"
                ) from first_error

            logger.info("Asking %s once for a corrected plan document", self.AGENT_ID.value)
            corrected, _ = await self._planning_turn(
                capabilities,
                request,
                render_correction_prompt(answer, str(first_error)),
            )
            try:
                document = extract_plan_document(corrected, task_id=request.task_id)
            except ValueError as second_error:
                raise PlanningError(
                    f"Agent {self.AGENT_ID.value!r} did not return a valid plan, even after "
                    f"one correction:\n{second_error}\n"
                    f"Nothing was recorded. Write the plan by hand and import it with "
                    f"'flowmarshal plan import'."
                ) from second_error

        return PlanningResponse(
            document=document,
            rationale=f"Proposed by {self.AGENT_ID.value} via {invocation.profile}",
        )

    async def _planning_turn(
        self,
        capabilities: AgentRuntimeCapabilities,
        request: PlanningRequest,
        prompt: str,
    ) -> tuple[str, AgentInvocation]:
        """Run one read-only planning call and return what the agent said."""
        invocation = self.build_planning(
            capabilities=capabilities,
            prompt=prompt,
            workspace=request.context.repository_root,
            timeout_seconds=self._settings.planning_timeout_seconds,
        )
        result = await self._runner.run(
            ProcessRequest(
                command=invocation.command,
                cwd=invocation.cwd,
                timeout_seconds=invocation.timeout_seconds,
                stdin_payload=invocation.stdin_payload,
            )
        )

        if result.outcome is ProcessOutcome.TIMED_OUT:
            raise PlanningError(
                f"Agent {self.AGENT_ID.value!r} did not answer within "
                f"{invocation.timeout_seconds:g}s. Nothing was recorded."
            )
        if result.outcome is not ProcessOutcome.COMPLETED:
            raise PlanningError(
                f"Agent {self.AGENT_ID.value!r} could not be started: "
                f"{result.detail or 'no detail'}"
            )
        if result.exit_code != 0:
            raise PlanningError(
                f"Agent {self.AGENT_ID.value!r} exited with {result.exit_code} while "
                f"planning: {result.first_stderr_line() or 'no output'}"
            )

        parser = self.parser(capabilities)
        for line in result.stdout.splitlines():
            parser.feed_stdout(line)
        parsed = parser.finish()
        return parsed.final_text or result.stdout, invocation

    def _require_execution_capability(self, capabilities: AgentRuntimeCapabilities) -> None:
        """Refuse to build a write invocation the probe does not support."""
        if not capabilities.installed:
            raise AgentNotSafeForHeadlessError(
                self.AGENT_ID.value,
                capabilities.safety_level.value,
                "the CLI is not installed or is disabled",
            )
        if not capabilities.safety_level.can_execute:
            raise AgentNotSafeForHeadlessError(
                self.AGENT_ID.value,
                capabilities.safety_level.value,
                "; ".join(capabilities.notes) or "no bounded headless write mode was found",
            )

    def _require_planning_capability(self, capabilities: AgentRuntimeCapabilities) -> None:
        if not capabilities.can_plan:
            raise AgentCannotPlanError(self.AGENT_ID.value)

    def _stdin_invocation(
        self,
        *,
        purpose: InvocationPurpose,
        args: list[str],
        prompt: str,
        workspace: Path,
        timeout_seconds: float,
        safety_level: HeadlessSafetyLevel,
        structured: StructuredOutputFormat,
        expects_session_id: bool,
        model: str | None,
        profile: str,
    ) -> AgentInvocation:
        """Assemble an invocation whose prompt travels on stdin.

        The preferred shape: a prompt on stdin has no length limit worth
        worrying about, never appears in a process listing, and cannot be
        mangled by quoting.
        """
        assert_no_forbidden_flags(self.AGENT_ID.value, args)
        return AgentInvocation(
            agent_id=self.AGENT_ID.value,
            purpose=purpose,
            executable=self._settings.executable,
            args=args,
            cwd=workspace,
            prompt_delivery=PromptDelivery.STDIN,
            stdin_payload=prompt,
            timeout_seconds=timeout_seconds,
            structured_output=structured,
            expects_session_id=expects_session_id,
            safety_level=safety_level,
            model=model,
            profile=profile,
        )

    def _check_argument_prompt(self, prompt: str) -> None:
        """Refuse an over-long prompt *before* the OS truncates it."""
        if len(prompt) > MAX_ARGUMENT_PROMPT_CHARS:
            raise PromptTooLargeError(self.AGENT_ID.value, len(prompt), MAX_ARGUMENT_PROMPT_CHARS)

    def _model_for(
        self, capabilities: AgentRuntimeCapabilities, requested: str | None
    ) -> str | None:
        """The model to pass, if the probe says the CLI accepts one.

        A model override is dropped rather than guessed at: passing ``--model``
        to a CLI that does not have it turns a run into an argument error.
        """
        chosen = requested or self._settings.model
        if chosen and capabilities.model_selection is not CapabilitySupport.SUPPORTED:
            logger.info(
                "Ignoring model %r for %s: the installed CLI does not document a model flag",
                chosen,
                self.AGENT_ID.value,
            )
            return None
        return chosen


def _usable_output(result: ProcessResult | None) -> str:
    """Help text from a probe, or empty when the probe did not produce any.

    Some CLIs print help to stderr, and some exit non-zero after printing it.
    Both are fine: what matters is whether there is text to read.
    """
    if result is None or result.outcome is not ProcessOutcome.COMPLETED:
        return ""
    text = result.stdout or result.stderr
    return text[:MAX_HELP_CHARS]


def _version_of(result: ProcessResult | None) -> str | None:
    if result is None or result.outcome is not ProcessOutcome.COMPLETED:
        return None
    return result.first_stdout_line() or result.first_stderr_line() or None
