"""Capabilities are observed from the installed CLI, never assumed (ADR-0013)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from flowmarshal.agents.antigravity import AntigravityAgentAdapter
from flowmarshal.agents.claude import ClaudeAgentAdapter
from flowmarshal.agents.codex import CodexAgentAdapter
from flowmarshal.agents.cursor import CursorAgentAdapter
from flowmarshal.agents.managed_base import has_flag, option_choices
from flowmarshal.config.models import AgentSettings
from flowmarshal.domain.agents import AgentCapabilities
from flowmarshal.domain.capabilities import (
    CapabilitySupport,
    HeadlessSafetyLevel,
    StructuredOutputFormat,
)

# --------------------------------------------------------------------------- #
# Reading help text
# --------------------------------------------------------------------------- #


def test_a_flag_is_matched_as_a_whole_word() -> None:
    """``--print`` must not be found inside ``--print-config``."""
    assert has_flag("  --print   Print response", "--print")
    assert not has_flag("  --print-config   Show config", "--print")
    assert not has_flag("", "--print")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            '--output-format <format>  (choices: "text", "json", "stream-json")',
            ("text", "json", "stream-json"),
        ),
        (
            "--sandbox <MODE>\n  [possible values: read-only, workspace-write]",
            ("read-only", "workspace-write"),
        ),
        ("--sandbox <MODE>  no documented values", ()),
    ],
)
def test_option_choices_reads_both_help_layouts(text: str, expected: tuple[str, ...]) -> None:
    flag = "--output-format" if "output-format" in text else "--sandbox"

    assert option_choices(text, flag) == expected


# --------------------------------------------------------------------------- #
# Claude
# --------------------------------------------------------------------------- #


async def test_claude_is_safe_headless_through_accept_edits(managed_agent_factory) -> None:
    adapter, _ = managed_agent_factory(
        ClaudeAgentAdapter,
        executable="claude",
        version="2.1.0 (Claude Code)",
        help_name="claude-help.txt",
    )

    observed = await adapter.probe_runtime(now=_now())

    assert observed.installed
    assert observed.version == "2.1.0 (Claude Code)"
    assert observed.safety_level is HeadlessSafetyLevel.SAFE_HEADLESS
    assert observed.structured_output.format is StructuredOutputFormat.JSON_STREAM
    assert observed.session_resume.support is CapabilitySupport.SUPPORTED
    assert observed.planning.support is CapabilitySupport.SUPPORTED
    assert observed.can_execute


async def test_claude_without_accept_edits_is_not_given_a_write_mode(
    managed_agent_factory,
) -> None:
    """The bypass flag is present in help, and is deliberately not used."""
    adapter, _ = managed_agent_factory(
        ClaudeAgentAdapter,
        executable="claude",
        help_text=(
            "  -p, --print  Print response and exit\n"
            '  --permission-mode <mode>  (choices: "bypassPermissions", "manual")\n'
            '  --output-format <format>  (choices: "text", "json")\n'
        ),
    )

    observed = await adapter.probe_runtime(now=_now())

    assert observed.safety_level is HeadlessSafetyLevel.READ_ONLY_HEADLESS
    assert not observed.can_execute
    assert any("bypass" in note for note in observed.notes)


async def test_an_absent_cli_is_unavailable(managed_agent_factory) -> None:
    adapter, _ = managed_agent_factory(ClaudeAgentAdapter, executable="claude", installed=False)

    observed = await adapter.probe_runtime(now=_now())

    assert not observed.installed
    assert observed.safety_level is HeadlessSafetyLevel.UNAVAILABLE
    assert not observed.can_execute
    assert not observed.can_plan


async def test_a_disabled_agent_is_never_probed(managed_agent_factory) -> None:
    adapter, runner = managed_agent_factory(
        ClaudeAgentAdapter,
        executable="claude",
        settings=AgentSettings(executable="claude", enabled=False),
    )

    observed = await adapter.probe_runtime(now=_now())

    assert observed.safety_level is HeadlessSafetyLevel.UNAVAILABLE
    assert runner.commands == ()


async def test_a_cli_that_answers_nothing_is_treated_as_interactive(
    managed_agent_factory,
) -> None:
    """Unknown is never optimistic: no help output means no automation."""
    adapter, _ = managed_agent_factory(ClaudeAgentAdapter, executable="claude", help_text="")

    observed = await adapter.probe_runtime(now=_now())

    assert observed.safety_level is HeadlessSafetyLevel.INTERACTIVE_REQUIRED
    assert not observed.can_execute


# --------------------------------------------------------------------------- #
# Codex
# --------------------------------------------------------------------------- #


async def test_codex_is_safe_headless_through_its_sandbox(managed_agent_factory) -> None:
    adapter, _ = managed_agent_factory(
        CodexAgentAdapter,
        executable="codex",
        version="codex-cli 0.146.1",
        help_name="codex-exec-help.txt",
    )

    observed = await adapter.probe_runtime(now=_now())

    assert observed.safety_level is HeadlessSafetyLevel.SAFE_HEADLESS
    assert observed.structured_output.format is StructuredOutputFormat.JSON_STREAM
    assert observed.session_resume.support is CapabilitySupport.SUPPORTED
    assert observed.planning.support is CapabilitySupport.SUPPORTED


async def test_codex_without_a_write_sandbox_can_only_read(managed_agent_factory) -> None:
    adapter, _ = managed_agent_factory(
        CodexAgentAdapter,
        executable="codex",
        help_text=(
            "Usage: codex exec [OPTIONS] [PROMPT]\n"
            "  -s, --sandbox <SANDBOX_MODE>\n"
            "      [possible values: read-only]\n"
            "      --json  Print events to stdout as JSONL\n"
        ),
    )

    observed = await adapter.probe_runtime(now=_now())

    assert observed.safety_level is HeadlessSafetyLevel.READ_ONLY_HEADLESS
    assert observed.can_plan
    assert not observed.can_execute


# --------------------------------------------------------------------------- #
# Cursor and Antigravity
# --------------------------------------------------------------------------- #


async def test_cursor_is_read_only_because_its_write_mode_is_a_bypass(
    managed_agent_factory,
) -> None:
    """Exactly the case ADR-0016 exists for."""
    adapter, _ = managed_agent_factory(
        CursorAgentAdapter,
        executable="agent",
        help_text=(
            "  -p, --print  Print output and exit\n"
            "  --force  Run every command without asking for approval\n"
            "  --output-format <format>\n"
        ),
    )

    observed = await adapter.probe_runtime(now=_now())

    assert observed.safety_level is HeadlessSafetyLevel.READ_ONLY_HEADLESS
    assert not observed.can_execute
    assert any("approv" in note for note in observed.notes)


async def test_cursor_would_become_executable_if_it_documented_a_bounded_mode(
    managed_agent_factory, monkeypatch
) -> None:
    """The policy is about the flag, not about the provider's name."""
    from flowmarshal.agents import cursor

    monkeypatch.setattr(
        cursor,
        "CURSOR_MARKERS",
        cursor.CURSOR_MARKERS.__class__(
            headless=("--print",),
            bounded_write=("--workspace-write",),
            read_only=("--print",),
        ),
    )
    adapter, _ = managed_agent_factory(
        CursorAgentAdapter,
        executable="agent",
        help_text="  --print  Print output\n  --workspace-write  Confine writes to the workspace\n",
    )

    observed = await adapter.probe_runtime(now=_now())

    assert observed.safety_level is HeadlessSafetyLevel.SAFE_HEADLESS


async def test_antigravity_claims_nothing_without_evidence(managed_agent_factory) -> None:
    adapter, _ = managed_agent_factory(
        AntigravityAgentAdapter,
        executable="agy",
        help_text="Usage: agy [command]\n  Interactive assistant.\n",
    )

    observed = await adapter.probe_runtime(now=_now())

    assert observed.safety_level is HeadlessSafetyLevel.INTERACTIVE_REQUIRED
    assert observed.structured_output.support is CapabilitySupport.UNSUPPORTED
    assert observed.session_resume.support is CapabilitySupport.UNSUPPORTED
    assert not observed.can_plan


# --------------------------------------------------------------------------- #
# Configuration versus reality
# --------------------------------------------------------------------------- #


async def test_the_probe_wins_over_a_declared_capability(
    managed_agent_factory, capability_service_factory
) -> None:
    """Configuration describes intent; the probe describes the installed binary."""
    adapter, _ = managed_agent_factory(
        ClaudeAgentAdapter,
        executable="claude",
        help_text="  -p, --print  Print response and exit\n",
        settings=AgentSettings(
            executable="claude",
            capabilities=AgentCapabilities(
                managed_execution=True, structured_output=True, session_resume=True
            ),
        ),
    )
    service = capability_service_factory(adapter)

    observed = await service.probe("claude")

    assert not observed.can_execute
    assert observed.structured_output.support is not CapabilitySupport.SUPPORTED
    assert any("the probe wins" in note for note in observed.notes)


async def test_capabilities_are_probed_once_per_command(
    managed_agent_factory, capability_service_factory
) -> None:
    adapter, runner = managed_agent_factory(
        ClaudeAgentAdapter, executable="claude", help_name="claude-help.txt"
    )
    service = capability_service_factory(adapter)

    await service.probe("claude")
    await service.probe("claude")

    assert len(runner.commands) == 2  # --version and --help, once each


def _now() -> datetime:
    return datetime(2026, 8, 7, 9, 0, tzinfo=UTC)
