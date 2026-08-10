"""Probing agents once, and letting the probe win over configuration.

Configuration says what the user *intends* an agent to be able to do. The probe
says what the installed binary actually offers. When they disagree the probe
wins, because a run built on a flag that does not exist fails at the OS with an
argument error, and a user who declared a capability their CLI lost after an
update deserves a clear message rather than that (ADR-0013).

Probes are cached for the lifetime of one command. They are cheap - two
non-agentive calls - but a scheduler starting four agents should not run eight
subprocesses to learn the same thing four times.
"""

from __future__ import annotations

import logging

from flowmarshal.agents.registry import AgentRegistry
from flowmarshal.domain.agents import AgentCapabilities
from flowmarshal.domain.capabilities import (
    AgentRuntimeCapabilities,
    CapabilitySupport,
    HeadlessSafetyLevel,
)
from flowmarshal.domain.clock import Clock
from flowmarshal.domain.managed import ManagedAgentAdapter
from flowmarshal.errors import AgentNotSafeForHeadlessError, UnknownAgentError

__all__ = ["AgentCapabilityService"]

logger = logging.getLogger(__name__)


class AgentCapabilityService:
    """Resolves the observed capabilities of the configured agents."""

    __slots__ = ("_cache", "_clock", "_registry")

    def __init__(self, registry: AgentRegistry, clock: Clock) -> None:
        self._registry = registry
        self._clock = clock
        self._cache: dict[str, AgentRuntimeCapabilities] = {}

    async def probe(self, agent_id: str, *, refresh: bool = False) -> AgentRuntimeCapabilities:
        """Observe one agent, reusing the answer within this command.

        Raises:
            UnknownAgentError: The id is not configured.
            AgentNotSafeForHeadlessError: The agent exists but is not a managed
                adapter at all - the built-in fake, for instance.
        """
        if not refresh and agent_id in self._cache:
            return self._cache[agent_id]

        adapter = self._registry.get(agent_id)
        if not isinstance(adapter, ManagedAgentAdapter):
            raise AgentNotSafeForHeadlessError(
                agent_id,
                HeadlessSafetyLevel.UNAVAILABLE.value,
                "this agent is not driven as an external process",
            )

        observed = await adapter.probe_runtime(now=self._clock.now())
        reconciled = self._reconcile(observed, adapter.descriptor.capabilities)
        self._cache[agent_id] = reconciled
        return reconciled

    async def probe_all(self, *, refresh: bool = False) -> tuple[AgentRuntimeCapabilities, ...]:
        """Observe every configured agent that can be driven as a process.

        Agents that are not managed adapters are skipped rather than reported as
        broken: the fake agent is not a CLI and never will be.
        """
        results: list[AgentRuntimeCapabilities] = []
        for adapter in self._registry:
            if not isinstance(adapter, ManagedAgentAdapter):
                continue
            results.append(await self.probe(adapter.agent_id, refresh=refresh))
        return tuple(results)

    def cached(self, agent_id: str) -> AgentRuntimeCapabilities | None:
        """What was already observed for this agent, if anything."""
        return self._cache.get(agent_id)

    def _reconcile(
        self, observed: AgentRuntimeCapabilities, declared: AgentCapabilities
    ) -> AgentRuntimeCapabilities:
        """Note where configuration and reality disagree.

        The observation is never *raised* to match configuration - that is the
        whole point - but a disagreement is recorded so ``agent probe`` can show
        the user that a declared capability is not there.

        Nothing is compared for a CLI that is not installed: "you declared
        structured output but the probe disagrees" would be nonsense when there
        was no probe. The one note that matters there is already present, and it
        says the executable is not on PATH.
        """
        if not observed.installed:
            return observed

        notes = list(observed.notes)

        if declared.structured_output and not observed.structured_output.support.is_supported:
            notes.append(
                "configuration declares structured output, but the installed CLI does not "
                "document it; the probe wins"
            )
        if declared.session_resume and not observed.session_resume.support.is_supported:
            notes.append(
                "configuration declares session resume, but the installed CLI does not "
                "document it; the probe wins"
            )
        if declared.managed_execution and not observed.safety_level.can_execute:
            notes.append(
                "configuration declares managed execution, but no bounded headless write "
                "mode was found; the probe wins"
            )
        if declared.model_selection and observed.model_selection is not CapabilitySupport.SUPPORTED:
            notes.append(
                "configuration declares model selection, but no model flag was found; "
                "any --model override will be ignored"
            )

        if notes == observed.notes:
            return observed
        return observed.model_copy(update={"notes": notes})


def require_agent(registry: AgentRegistry, agent_id: str) -> ManagedAgentAdapter:
    """Resolve an agent FlowMarshal can drive as a process.

    Raises:
        UnknownAgentError: The id is not configured.
        AgentNotSafeForHeadlessError: It is configured but not managed.
    """
    adapter = registry.get(agent_id)
    if not isinstance(adapter, ManagedAgentAdapter):
        raise AgentNotSafeForHeadlessError(
            agent_id,
            HeadlessSafetyLevel.UNAVAILABLE.value,
            "this agent is not driven as an external process",
        )
    return adapter


def known_agent_ids(registry: AgentRegistry) -> tuple[str, ...]:
    """Configured agent ids, for error messages."""
    return tuple(registry.ids)


def ensure_known(registry: AgentRegistry, agent_id: str) -> None:
    """Fail early when an agent id does not exist at all."""
    if agent_id not in set(registry.ids):
        raise UnknownAgentError(agent_id, registry.ids)
