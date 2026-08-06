"""Agent registry construction and lookup."""

from __future__ import annotations

import pytest

from flowmarshal.agents.registry import build_registry
from flowmarshal.config.models import FlowMarshalConfig
from flowmarshal.domain.agents import AgentId
from flowmarshal.errors import UnknownAgentError
from flowmarshal.processes.fake import FakeProcessRunner

EXPECTED_EXECUTABLES = {
    "claude": "claude",
    "codex": "codex",
    "cursor": "agent",
    "antigravity": "agy",
    "fake": "internal",
}


@pytest.fixture
def registry(default_config: FlowMarshalConfig):
    return build_registry(default_config, FakeProcessRunner())


def test_registers_every_agent_in_display_order(registry) -> None:
    assert registry.ids == ("claude", "codex", "cursor", "antigravity", "fake")
    assert len(registry) == 5


def test_each_agent_exposes_its_configured_executable(registry) -> None:
    actual = {adapter.agent_id: adapter.executable for adapter in registry}

    assert actual == EXPECTED_EXECUTABLES


def test_display_names_match_the_doctor_table(registry) -> None:
    names = [adapter.display_name for adapter in registry]

    assert names == ["Claude", "Codex", "Cursor Agent", "Antigravity", "Fake"]


def test_unknown_agent_raises_with_an_actionable_message(registry) -> None:
    with pytest.raises(UnknownAgentError) as excinfo:
        registry.get("gemini")

    message = str(excinfo.value)
    assert "gemini" in message
    assert "claude" in message
    assert "flowmarshal agent list" in message


def test_external_excludes_the_fake_agent(registry) -> None:
    external = [adapter.agent_id for adapter in registry.external()]

    assert external == ["claude", "codex", "cursor", "antigravity"]
    assert AgentId.FAKE.value not in external


def test_membership_test(registry) -> None:
    assert "codex" in registry
    assert "gemini" not in registry
    assert 42 not in registry


def test_an_agent_removed_from_configuration_disappears() -> None:
    config = FlowMarshalConfig()
    del config.agents["antigravity"]

    registry = build_registry(config, FakeProcessRunner())

    assert "antigravity" not in registry
    assert registry.ids == ("claude", "codex", "cursor", "fake")


def test_a_reconfigured_executable_is_used() -> None:
    config = FlowMarshalConfig()
    config.agents["cursor"].executable = "cursor-agent"

    registry = build_registry(config, FakeProcessRunner())

    assert registry.get("cursor").executable == "cursor-agent"
