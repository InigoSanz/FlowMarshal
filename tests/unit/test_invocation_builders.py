"""Exactly what FlowMarshal would run, argument by argument.

The one place where a mistake is silent and expensive: a wrong flag either
fails at the OS or, far worse, quietly disarms a provider. These tests assert
the argv itself.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from flowmarshal.agents.antigravity import AntigravityAgentAdapter
from flowmarshal.agents.claude import ClaudeAgentAdapter
from flowmarshal.agents.codex import CodexAgentAdapter
from flowmarshal.agents.cursor import CursorAgentAdapter
from flowmarshal.agents.safety import FORBIDDEN_FLAGS, find_forbidden_flags
from flowmarshal.config.models import AgentSettings
from flowmarshal.domain.capabilities import AgentRuntimeCapabilities
from flowmarshal.domain.invocation import (
    MAX_ARGUMENT_PROMPT_CHARS,
    InvocationPurpose,
    PromptDelivery,
)
from flowmarshal.errors import AgentCannotPlanError, AgentNotSafeForHeadlessError

NOW = datetime(2026, 8, 7, 9, 0, tzinfo=UTC)
WORKSPACE = Path("C:/w/abc/task/ws")


async def _capabilities(adapter: object) -> AgentRuntimeCapabilities:
    return await adapter.probe_runtime(now=NOW)  # type: ignore[attr-defined,no-any-return]


# --------------------------------------------------------------------------- #
# Claude
# --------------------------------------------------------------------------- #


async def test_claude_execution_argv(managed_agent_factory) -> None:
    adapter, _ = managed_agent_factory(
        ClaudeAgentAdapter, executable="claude", help_name="claude-help.txt"
    )
    observed = await _capabilities(adapter)

    invocation = adapter.build_execution(
        capabilities=observed,
        prompt="do the work",
        workspace=WORKSPACE,
        timeout_seconds=1800,
    )

    assert invocation.command == [
        "claude",
        "--print",
        "--permission-mode",
        "acceptEdits",
        "--output-format",
        "stream-json",
        "--verbose",
    ]
    assert invocation.prompt_delivery is PromptDelivery.STDIN
    assert invocation.stdin_payload == "do the work"
    assert invocation.cwd == WORKSPACE
    assert invocation.timeout_seconds == 1800


async def test_claude_planning_is_read_only(managed_agent_factory) -> None:
    adapter, _ = managed_agent_factory(
        ClaudeAgentAdapter, executable="claude", help_name="claude-help.txt"
    )
    observed = await _capabilities(adapter)

    invocation = adapter.build_planning(
        capabilities=observed, prompt="plan it", workspace=WORKSPACE, timeout_seconds=600
    )

    assert "--permission-mode" in invocation.args
    assert invocation.args[invocation.args.index("--permission-mode") + 1] == "plan"
    assert "acceptEdits" not in invocation.args
    assert invocation.purpose is InvocationPurpose.PLANNING
    assert not invocation.safety_level.can_execute


async def test_claude_resumes_a_session_when_asked(managed_agent_factory) -> None:
    adapter, _ = managed_agent_factory(
        ClaudeAgentAdapter, executable="claude", help_name="claude-help.txt"
    )
    observed = await _capabilities(adapter)

    invocation = adapter.build_execution(
        capabilities=observed,
        prompt="carry on",
        workspace=WORKSPACE,
        timeout_seconds=60,
        resume_session_id="11111111-2222-3333-4444-555555555555",
    )

    assert "--resume" in invocation.args
    assert "11111111-2222-3333-4444-555555555555" in invocation.args


# --------------------------------------------------------------------------- #
# Codex
# --------------------------------------------------------------------------- #


async def test_codex_execution_argv(managed_agent_factory) -> None:
    adapter, _ = managed_agent_factory(
        CodexAgentAdapter, executable="codex", help_name="codex-exec-help.txt"
    )
    observed = await _capabilities(adapter)

    invocation = adapter.build_execution(
        capabilities=observed, prompt="do the work", workspace=WORKSPACE, timeout_seconds=900
    )

    assert invocation.command == [
        "codex",
        "exec",
        "--json",
        "--sandbox",
        "workspace-write",
        "--cd",
        str(WORKSPACE),
        "-",
    ]
    assert invocation.stdin_payload == "do the work"


async def test_codex_planning_uses_the_read_only_sandbox(managed_agent_factory) -> None:
    adapter, _ = managed_agent_factory(
        CodexAgentAdapter, executable="codex", help_name="codex-exec-help.txt"
    )
    observed = await _capabilities(adapter)

    invocation = adapter.build_planning(
        capabilities=observed, prompt="plan it", workspace=WORKSPACE, timeout_seconds=600
    )

    assert "read-only" in invocation.args
    assert "workspace-write" not in invocation.args


async def test_codex_resume_becomes_a_subcommand(managed_agent_factory) -> None:
    adapter, _ = managed_agent_factory(
        CodexAgentAdapter, executable="codex", help_name="codex-exec-help.txt"
    )
    observed = await _capabilities(adapter)

    invocation = adapter.build_execution(
        capabilities=observed,
        prompt="carry on",
        workspace=WORKSPACE,
        timeout_seconds=60,
        resume_session_id="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
    )

    assert invocation.args[:3] == ["exec", "resume", "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"]
    assert "resume" in invocation.profile


# --------------------------------------------------------------------------- #
# Models
# --------------------------------------------------------------------------- #


async def test_a_model_is_passed_when_the_probe_found_the_flag(managed_agent_factory) -> None:
    adapter, _ = managed_agent_factory(
        CodexAgentAdapter, executable="codex", help_name="codex-exec-help.txt"
    )
    observed = await _capabilities(adapter)

    invocation = adapter.build_execution(
        capabilities=observed,
        prompt="p",
        workspace=WORKSPACE,
        timeout_seconds=60,
        model="whatever-the-user-typed",
    )

    assert "--model" in invocation.args
    assert "whatever-the-user-typed" in invocation.args
    assert invocation.model == "whatever-the-user-typed"


async def test_a_model_is_dropped_when_the_cli_has_no_model_flag(managed_agent_factory) -> None:
    """Passing a flag that does not exist turns a run into an argument error."""
    adapter, _ = managed_agent_factory(
        CodexAgentAdapter,
        executable="codex",
        help_text=(
            "Usage: codex exec [OPTIONS] [PROMPT]\n"
            "  -s, --sandbox <MODE>  [possible values: read-only, workspace-write]\n"
            "      --json  Print events to stdout as JSONL\n"
        ),
    )
    observed = await _capabilities(adapter)

    invocation = adapter.build_execution(
        capabilities=observed,
        prompt="p",
        workspace=WORKSPACE,
        timeout_seconds=60,
        model="some-model",
    )

    assert "--model" not in invocation.args
    assert invocation.model is None


# --------------------------------------------------------------------------- #
# Refusals
# --------------------------------------------------------------------------- #


async def test_a_read_only_agent_refuses_to_build_a_write_invocation(
    managed_agent_factory,
) -> None:
    adapter, _ = managed_agent_factory(
        CursorAgentAdapter,
        executable="agent",
        help_text="  -p, --print  Print output\n  --force  Skip approvals\n",
    )
    observed = await _capabilities(adapter)

    with pytest.raises(AgentNotSafeForHeadlessError) as error:
        adapter.build_execution(
            capabilities=observed, prompt="p", workspace=WORKSPACE, timeout_seconds=60
        )

    assert "does not disable" in str(error.value)
    assert "phase 6" in str(error.value)


async def test_an_agent_without_a_read_only_mode_refuses_to_plan(
    managed_agent_factory,
) -> None:
    adapter, _ = managed_agent_factory(
        AntigravityAgentAdapter, executable="agy", help_text="Usage: agy\n"
    )
    observed = await _capabilities(adapter)

    with pytest.raises(AgentCannotPlanError):
        adapter.build_planning(
            capabilities=observed, prompt="p", workspace=WORKSPACE, timeout_seconds=60
        )


async def test_an_absent_cli_refuses_before_anything_is_built(managed_agent_factory) -> None:
    adapter, _ = managed_agent_factory(ClaudeAgentAdapter, executable="claude", installed=False)
    observed = await _capabilities(adapter)

    with pytest.raises(AgentNotSafeForHeadlessError, match="not installed"):
        adapter.build_execution(
            capabilities=observed, prompt="p", workspace=WORKSPACE, timeout_seconds=60
        )


# --------------------------------------------------------------------------- #
# The safety policy itself
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "adapter_type,executable,help_name",
    [
        (ClaudeAgentAdapter, "claude", "claude-help.txt"),
        (CodexAgentAdapter, "codex", "codex-exec-help.txt"),
    ],
)
async def test_no_builder_ever_emits_a_flag_that_disarms_a_provider(
    managed_agent_factory, adapter_type, executable, help_name
) -> None:
    """Both CLIs document a bypass flag. Neither invocation contains one."""
    adapter, _ = managed_agent_factory(adapter_type, executable=executable, help_name=help_name)
    observed = await _capabilities(adapter)

    execution = adapter.build_execution(
        capabilities=observed, prompt="p", workspace=WORKSPACE, timeout_seconds=60
    )
    planning = adapter.build_planning(
        capabilities=observed, prompt="p", workspace=WORKSPACE, timeout_seconds=60
    )

    assert find_forbidden_flags(execution.command) == ()
    assert find_forbidden_flags(planning.command) == ()


@pytest.mark.parametrize("flag", FORBIDDEN_FLAGS)
def test_every_forbidden_flag_is_detected(flag: str) -> None:
    assert find_forbidden_flags(["cli", flag]) == (flag,)
    assert find_forbidden_flags(["cli", f"{flag}=true"]) == (f"{flag}=true",)


def test_an_unbounded_sandbox_value_counts_as_forbidden() -> None:
    assert find_forbidden_flags(["codex", "--sandbox", "danger-full-access"])
    assert find_forbidden_flags(["claude", "--permission-mode", "bypassPermissions"])


# --------------------------------------------------------------------------- #
# Prompt delivery
# --------------------------------------------------------------------------- #


async def test_the_prompt_never_appears_in_the_command_line(managed_agent_factory) -> None:
    """It travels on stdin: no length limit, and nothing in a process listing."""
    adapter, _ = managed_agent_factory(
        ClaudeAgentAdapter, executable="claude", help_name="claude-help.txt"
    )
    observed = await _capabilities(adapter)
    secret_looking = "SECRET-DO-NOT-LEAK " * 100

    invocation = adapter.build_execution(
        capabilities=observed, prompt=secret_looking, workspace=WORKSPACE, timeout_seconds=60
    )

    assert all("SECRET" not in argument for argument in invocation.command)
    assert invocation.stdin_payload == secret_looking
    assert invocation.prompt_characters == len(secret_looking)


async def test_the_recorded_command_is_redacted(managed_agent_factory) -> None:
    adapter, _ = managed_agent_factory(
        ClaudeAgentAdapter,
        executable="claude",
        help_name="claude-help.txt",
        settings=AgentSettings(executable="claude", model="sk-not-really-a-key-000000000000"),
    )
    observed = await _capabilities(adapter)

    invocation = adapter.build_execution(
        capabilities=observed, prompt="p", workspace=WORKSPACE, timeout_seconds=60
    )

    assert "[REDACTED]" in " ".join(invocation.redacted_command())


def test_the_argument_prompt_limit_is_below_the_windows_command_line_limit() -> None:
    """Windows truncates at ~32 767; refusing well before that is the point."""
    assert MAX_ARGUMENT_PROMPT_CHARS < 32_767
