"""``flowmarshal doctor`` behaviour, especially on a machine missing everything."""

from __future__ import annotations

from pathlib import Path

import pytest

from flowmarshal.agents.registry import build_registry
from flowmarshal.config.models import FlowMarshalConfig
from flowmarshal.diagnostics.checks import GitBranchCheck, PtyHostCheck
from flowmarshal.diagnostics.context import DiagnosticContext
from flowmarshal.diagnostics.runner import build_default_checks, run_checks
from flowmarshal.domain.diagnostics import CheckResult, CheckStatus, DiagnosticCheck
from flowmarshal.git.cli_client import GitCliClient
from flowmarshal.processes.fake import FakeProcessRunner

CWD = Path("C:\\Repositorio Personal\\pedidos-api")


def make_context(
    config: FlowMarshalConfig,
    runner: FakeProcessRunner,
    resolver,
    *,
    cwd: Path = CWD,
) -> DiagnosticContext:
    return DiagnosticContext(
        cwd=cwd,
        config=config,
        runner=runner,
        git=GitCliClient(runner),
        registry=build_registry(config, runner, resolver=resolver),
    )


def by_name(results) -> dict[str, CheckResult]:
    return {result.name: result for result in results}


async def test_doctor_completes_when_no_tool_is_installed(default_config, resolver_factory) -> None:
    runner = FakeProcessRunner()
    context = make_context(default_config, runner, resolver_factory({}))

    results = by_name(
        await run_checks(build_default_checks(context, resolver=resolver_factory({})))
    )

    assert results["Git"].status is CheckStatus.NOT_FOUND
    assert results["Claude"].status is CheckStatus.NOT_FOUND
    assert results["Codex"].status is CheckStatus.NOT_FOUND
    assert results["Cursor Agent"].status is CheckStatus.NOT_FOUND
    assert results["Antigravity"].status is CheckStatus.NOT_FOUND
    assert results["Docker"].status is CheckStatus.NOT_FOUND
    assert results["Docker Compose"].status is CheckStatus.NOT_FOUND
    assert results["PTY Host"].status is CheckStatus.NOT_INSTALLED
    assert results["Repository"].status is CheckStatus.INFO

    # A missing tool is information, never a failure.
    assert not any(result.status.is_failure for result in results.values())


async def test_doctor_row_order_is_deterministic(default_config, resolver_factory) -> None:
    runner = FakeProcessRunner()
    context = make_context(default_config, runner, resolver_factory({}))
    checks = build_default_checks(context, resolver=resolver_factory({}))

    names = [result.name for result in await run_checks(checks)]

    assert names == [check.name for check in checks]
    assert names[:4] == ["Operating System", "Python", "Working Directory", "Git"]
    assert names[4:8] == ["Claude", "Codex", "Cursor Agent", "Antigravity"]


async def test_doctor_reports_an_installed_toolchain(default_config, resolver_factory) -> None:
    resolver = resolver_factory(
        {
            "git": "C:\\Program Files\\Git\\cmd\\git.exe",
            "docker": "C:\\Program Files\\Docker\\docker.exe",
            "claude": "C:\\bin\\claude.exe",
        }
    )
    runner = FakeProcessRunner()
    runner.register(["git", "--version"], stdout="git version 2.48.1.windows.1\n")
    runner.register(["docker", "--version"], stdout="Docker version 28.5.2\n")
    runner.register(["docker", "compose", "version"], stdout="Docker Compose version v2.40.3\n")
    runner.register(["claude", "--version"], stdout="2.1.223 (Claude Code)\n")
    runner.register(["git", "rev-parse", "--show-toplevel"], stdout=f"{CWD}\n")
    runner.register(["git", "rev-parse", "--abbrev-ref", "HEAD"], stdout="develop\n")
    runner.register(["git", "rev-parse", "--short", "HEAD"], stdout="716e9d2\n")
    runner.register(["git", "remote", "get-url", "origin"], stdout="ssh://git@srv/p.git\n")
    runner.register(["git", "status", "--porcelain"], stdout=" M a.py\n")

    context = make_context(default_config, runner, resolver)
    results = by_name(await run_checks(build_default_checks(context, resolver=resolver)))

    assert results["Git"].status is CheckStatus.OK
    assert results["Git"].detail == "git version 2.48.1.windows.1"
    assert results["Claude"].detail == "2.1.223 (Claude Code)"
    assert results["Docker Compose"].status is CheckStatus.OK
    assert results["Repository"].status is CheckStatus.OK
    assert "pedidos-api" in results["Repository"].detail
    assert results["Git Branch"].detail == "develop @ 716e9d2"
    assert results["Remote origin"].detail == "ssh://git@srv/p.git"
    assert results["Pending changes"].status is CheckStatus.WARNING
    assert "1 uncommitted entry" in results["Pending changes"].detail


async def test_the_repository_snapshot_is_fetched_once(default_config, resolver_factory) -> None:
    """Four checks read the repository; git must still run only one set of commands."""
    resolver = resolver_factory({"git": "C:\\git.exe"})
    runner = FakeProcessRunner()
    runner.register(["git", "rev-parse", "--show-toplevel"], stdout=f"{CWD}\n")
    runner.register(["git", "rev-parse", "--abbrev-ref", "HEAD"], stdout="main\n")
    runner.register(["git", "rev-parse", "--short", "HEAD"], stdout="abc1234\n")
    runner.register(["git", "remote", "get-url", "origin"], exit_code=2)
    runner.register(["git", "status", "--porcelain"], stdout="")

    context = make_context(default_config, runner, resolver)
    await run_checks(
        [
            GitBranchCheck(context),
            GitBranchCheck(context),
            GitBranchCheck(context),
        ]
    )

    assert runner.commands.count(("git", "rev-parse", "--show-toplevel")) == 1


async def test_a_disabled_agent_is_reported_as_info(resolver_factory) -> None:
    config = FlowMarshalConfig()
    config.agents["codex"].enabled = False
    runner = FakeProcessRunner()
    resolver = resolver_factory({"codex": "C:\\bin\\codex.exe"})

    context = make_context(config, runner, resolver)
    results = by_name(await run_checks(build_default_checks(context, resolver=resolver)))

    assert results["Codex"].status is CheckStatus.INFO


async def test_pty_host_states(default_config, resolver_factory, tmp_path: Path) -> None:
    runner = FakeProcessRunner()

    not_configured = make_context(default_config, runner, resolver_factory({}))
    assert (await PtyHostCheck(not_configured).run()).status is CheckStatus.NOT_INSTALLED

    missing = FlowMarshalConfig()
    missing.pty.host_path = tmp_path / "FlowMarshal.PtyHost.exe"
    context = make_context(missing, runner, resolver_factory({}))
    assert (await PtyHostCheck(context).run()).status is CheckStatus.NOT_FOUND

    present = FlowMarshalConfig()
    host = tmp_path / "FlowMarshal.PtyHost.exe"
    host.write_bytes(b"")
    present.pty.host_path = host
    context = make_context(present, runner, resolver_factory({}))
    assert (await PtyHostCheck(context).run()).status is CheckStatus.OK

    disabled = FlowMarshalConfig()
    disabled.pty.enabled = False
    context = make_context(disabled, runner, resolver_factory({}))
    assert (await PtyHostCheck(context).run()).status is CheckStatus.INFO


class ExplodingCheck(DiagnosticCheck):
    """A check that misbehaves, to prove one failure cannot abort the run."""

    @property
    def name(self) -> str:
        return "Exploding"

    async def run(self) -> CheckResult:
        raise RuntimeError("disk on fire")


async def test_a_raising_check_becomes_an_error_row(default_config, resolver_factory) -> None:
    context = make_context(default_config, FakeProcessRunner(), resolver_factory({}))

    results = await run_checks([ExplodingCheck(), GitBranchCheck(context)])

    assert results[0].status is CheckStatus.ERROR
    assert "disk on fire" in results[0].detail
    assert results[0].status.is_failure
    assert results[1].name == "Git Branch"


@pytest.mark.parametrize(
    ("status", "label"),
    [
        (CheckStatus.OK, "OK"),
        (CheckStatus.NOT_FOUND, "NOT FOUND"),
        (CheckStatus.NOT_INSTALLED, "NOT INSTALLED"),
        (CheckStatus.WARNING, "WARNING"),
    ],
)
def test_status_labels(status: CheckStatus, label: str) -> None:
    assert status.label == label
