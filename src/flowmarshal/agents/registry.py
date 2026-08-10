"""Agent registry.

The rest of FlowMarshal asks the registry for an adapter; it never imports a
concrete agent class. Adding a fifth CLI later means adding one entry here.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator

from flowmarshal.agents.antigravity import AntigravityAgentAdapter
from flowmarshal.agents.base import ExecutableResolver, ExternalCliAgentAdapter
from flowmarshal.agents.claude import ClaudeAgentAdapter
from flowmarshal.agents.codex import CodexAgentAdapter
from flowmarshal.agents.cursor import CursorAgentAdapter
from flowmarshal.agents.fake import FakeAgentAdapter
from flowmarshal.config.models import FlowMarshalConfig
from flowmarshal.domain.agents import AgentAdapter, AgentId
from flowmarshal.domain.clock import Clock
from flowmarshal.domain.process import ProcessRunner
from flowmarshal.errors import UnknownAgentError
from flowmarshal.processes.executables import resolve_executable

__all__ = ["AgentRegistry", "build_registry"]

#: Declaration order is also display order in ``flowmarshal agent list``.
EXTERNAL_ADAPTERS: dict[AgentId, type[ExternalCliAgentAdapter]] = {
    AgentId.CLAUDE: ClaudeAgentAdapter,
    AgentId.CODEX: CodexAgentAdapter,
    AgentId.CURSOR: CursorAgentAdapter,
    AgentId.ANTIGRAVITY: AntigravityAgentAdapter,
}


class AgentRegistry:
    """An ordered, immutable collection of adapters keyed by agent id."""

    __slots__ = ("_adapters",)

    def __init__(self, adapters: Iterable[AgentAdapter]) -> None:
        self._adapters: dict[str, AgentAdapter] = {
            adapter.agent_id: adapter for adapter in adapters
        }

    def __iter__(self) -> Iterator[AgentAdapter]:
        return iter(self._adapters.values())

    def __len__(self) -> int:
        return len(self._adapters)

    def __contains__(self, agent_id: object) -> bool:
        return isinstance(agent_id, str) and agent_id in self._adapters

    @property
    def ids(self) -> tuple[str, ...]:
        """Registered agent ids, in display order."""
        return tuple(self._adapters)

    def get(self, agent_id: str) -> AgentAdapter:
        """Return the adapter for ``agent_id``.

        Raises:
            UnknownAgentError: The id is not registered. The message lists the
                ids that are, so the user does not have to guess.
        """
        adapter = self._adapters.get(agent_id)
        if adapter is None:
            raise UnknownAgentError(agent_id, self.ids)
        return adapter

    def external(self) -> tuple[AgentAdapter, ...]:
        """Every adapter backed by a real CLI, i.e. all but ``fake``."""
        return tuple(
            adapter for adapter in self._adapters.values() if adapter.agent_id != AgentId.FAKE.value
        )


def build_registry(
    config: FlowMarshalConfig,
    runner: ProcessRunner,
    *,
    resolver: ExecutableResolver = resolve_executable,
    clock: Clock | None = None,
) -> AgentRegistry:
    """Instantiate the adapters described by ``config``.

    Agents absent from the configuration are simply not registered, so a user
    who removes ``antigravity`` from their YAML stops seeing it everywhere.

    Args:
        config: Effective configuration.
        runner: Process runner handed to the real adapters.
        resolver: PATH lookup, overridable in tests.
        clock: Timestamp source for the fake agent's executions and for the
            capability probes of the real ones.
    """
    adapters: list[AgentAdapter] = []

    for agent_id, adapter_type in EXTERNAL_ADAPTERS.items():
        settings = config.agent(agent_id.value)
        if settings is None:
            continue
        adapters.append(adapter_type(settings, runner, resolver=resolver, clock=clock))

    fake_settings = config.agent(AgentId.FAKE.value)
    if fake_settings is not None:
        adapters.append(FakeAgentAdapter(fake_settings, clock=clock))

    return AgentRegistry(adapters)
