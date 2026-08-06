"""Agent adapters.

Every case uses ``FakeProcessRunner`` and a stubbed resolver, so no real agent
CLI is ever launched and the results do not depend on what is installed.
"""

from __future__ import annotations

import pytest

from flowmarshal.agents.claude import ClaudeAgentAdapter
from flowmarshal.agents.codex import CodexAgentAdapter
from flowmarshal.agents.cursor import CursorAgentAdapter
from flowmarshal.agents.fake import FAKE_AGENT_VERSION, FakeAgentAdapter
from flowmarshal.domain.agents import AgentCapabilities, AgentProbeStatus
from flowmarshal.domain.process import ProcessOutcome
from flowmarshal.processes.fake import FakeProcessRunner

CLAUDE_PATH = "C:\\Users\\Test User\\.local\\bin\\claude.exe"


@pytest.fixture
def runner() -> FakeProcessRunner:
    return FakeProcessRunner()


async def test_probe_reports_the_version(runner, resolver_factory, settings_factory) -> None:
    runner.register(["claude", "--version"], stdout="2.1.223 (Claude Code)\n")
    adapter = ClaudeAgentAdapter(
        settings_factory(executable="claude"),
        runner,
        resolver=resolver_factory({"claude": CLAUDE_PATH}),
    )

    result = await adapter.probe()

    assert result.status is AgentProbeStatus.AVAILABLE
    assert result.available
    assert result.version == "2.1.223 (Claude Code)"
    assert result.resolved_path is not None
    assert str(result.resolved_path) == CLAUDE_PATH
    assert runner.commands == (("claude", "--version"),)


async def test_probe_reports_a_missing_executable(
    runner, resolver_factory, settings_factory
) -> None:
    adapter = CodexAgentAdapter(
        settings_factory(executable="codex"), runner, resolver=resolver_factory({})
    )

    result = await adapter.probe()

    assert result.status is AgentProbeStatus.NOT_FOUND
    assert not result.available
    assert "is not on PATH" in result.detail
    assert "agents.codex.executable" in result.detail
    assert runner.commands == (), "a missing executable must not be launched"


async def test_probe_reports_a_disabled_agent(runner, resolver_factory, settings_factory) -> None:
    adapter = CodexAgentAdapter(
        settings_factory(executable="codex", enabled=False),
        runner,
        resolver=resolver_factory({"codex": "C:\\tools\\codex.exe"}),
    )

    result = await adapter.probe()

    assert result.status is AgentProbeStatus.DISABLED
    assert "agents.codex.enabled" in result.detail
    assert runner.commands == ()


async def test_a_non_zero_exit_code_still_means_available(
    runner, resolver_factory, settings_factory
) -> None:
    """Not every CLI implements ``--version``; presence is what matters."""
    runner.register(["agent", "--version"], exit_code=2, stderr="unknown flag: --version\n")
    adapter = CursorAgentAdapter(
        settings_factory(executable="agent"),
        runner,
        resolver=resolver_factory({"agent": "C:\\tools\\agent.exe"}),
    )

    result = await adapter.probe()

    assert result.status is AgentProbeStatus.AVAILABLE
    assert result.exit_code == 2
    assert "exited with 2" in result.detail
    assert "unknown flag: --version" in result.detail


async def test_a_timed_out_probe_still_means_available(
    runner, resolver_factory, settings_factory
) -> None:
    runner.register(
        ["claude", "--version"],
        outcome=ProcessOutcome.TIMED_OUT,
        detail="Timed out after 5s",
    )
    adapter = ClaudeAgentAdapter(
        settings_factory(executable="claude", probe_timeout_seconds=5),
        runner,
        resolver=resolver_factory({"claude": CLAUDE_PATH}),
    )

    result = await adapter.probe()

    assert result.status is AgentProbeStatus.AVAILABLE
    assert "did not answer within 5s" in result.detail


async def test_a_failed_start_is_an_error(runner, resolver_factory, settings_factory) -> None:
    runner.register(
        ["claude", "--version"],
        outcome=ProcessOutcome.FAILED_TO_START,
        detail="Could not start C:\\bad\\claude.exe: Access is denied",
    )
    adapter = ClaudeAgentAdapter(
        settings_factory(executable="claude"),
        runner,
        resolver=resolver_factory({"claude": CLAUDE_PATH}),
    )

    result = await adapter.probe()

    assert result.status is AgentProbeStatus.ERROR
    assert "Access is denied" in result.detail


async def test_no_version_args_skips_the_query(runner, resolver_factory, settings_factory) -> None:
    adapter = ClaudeAgentAdapter(
        settings_factory(executable="claude", version_args=[]),
        runner,
        resolver=resolver_factory({"claude": CLAUDE_PATH}),
    )

    result = await adapter.probe()

    assert result.status is AgentProbeStatus.AVAILABLE
    assert result.version is None
    assert runner.commands == ()


async def test_custom_version_args_are_used(runner, resolver_factory, settings_factory) -> None:
    runner.register(["agy", "version", "--short"], stdout="1.1.10\n")
    adapter = CursorAgentAdapter(
        settings_factory(executable="agy", version_args=["version", "--short"]),
        runner,
        resolver=resolver_factory({"agy": "C:\\tools\\agy.exe"}),
    )

    result = await adapter.probe()

    assert result.version == "1.1.10"
    assert runner.commands == (("agy", "version", "--short"),)


async def test_version_falls_back_to_stderr(runner, resolver_factory, settings_factory) -> None:
    """Several CLIs print their banner on stderr."""
    runner.register(["claude", "--version"], stdout="", stderr="claude 9.9.9\n")
    adapter = ClaudeAgentAdapter(
        settings_factory(executable="claude"),
        runner,
        resolver=resolver_factory({"claude": CLAUDE_PATH}),
    )

    assert (await adapter.probe()).version == "claude 9.9.9"


def test_capabilities_can_be_overridden_by_configuration(
    runner, resolver_factory, settings_factory
) -> None:
    override = AgentCapabilities(interactive=False, pty_required=False)
    adapter = ClaudeAgentAdapter(
        settings_factory(executable="claude", capabilities=override),
        runner,
        resolver=resolver_factory({}),
    )

    assert adapter.descriptor.capabilities == override
    assert not adapter.descriptor.capabilities.pty_required


def test_default_capabilities_are_declared(runner, resolver_factory, settings_factory) -> None:
    adapter = ClaudeAgentAdapter(
        settings_factory(executable="claude"), runner, resolver=resolver_factory({})
    )

    capabilities = adapter.descriptor.capabilities
    assert capabilities.interactive
    assert capabilities.managed_execution
    assert capabilities.pty_required


async def test_the_fake_agent_is_always_available_without_any_process() -> None:
    adapter = FakeAgentAdapter()

    result = await adapter.probe()

    assert result.status is AgentProbeStatus.AVAILABLE
    assert result.version == FAKE_AGENT_VERSION
    assert result.executable == "internal"
    assert result.resolved_path is None
    assert not adapter.descriptor.capabilities.pty_required


async def test_the_fake_agent_can_simulate_being_unavailable() -> None:
    adapter = FakeAgentAdapter(status=AgentProbeStatus.NOT_FOUND)

    result = await adapter.probe()

    assert not result.available
    assert result.version is None
