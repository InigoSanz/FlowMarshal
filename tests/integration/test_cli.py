"""End-to-end CLI tests.

``PATH`` is emptied for most of them, which does two things at once: it makes
the results independent of what the developer has installed, and it exercises
the "nothing is available" path that ``doctor`` exists to handle.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from flowmarshal import get_version
from flowmarshal.cli.app import app
from flowmarshal.config.paths import project_config_dir

cli = CliRunner()


@pytest.fixture
def workspace(path_with_spaces: Path, monkeypatch) -> Path:
    """An empty directory that is the process cwd, with no tools on PATH."""
    monkeypatch.chdir(path_with_spaces)
    monkeypatch.setenv("PATH", str(path_with_spaces / "empty"))
    return path_with_spaces


def test_version_flag(workspace: Path) -> None:
    result = cli.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.output.strip() == f"flowmarshal {get_version()}"


def test_no_arguments_shows_help(workspace: Path) -> None:
    result = cli.invoke(app, [])

    assert result.exit_code != 0
    assert "doctor" in result.output
    assert "init" in result.output


def test_doctor_succeeds_with_no_tools_installed(workspace: Path) -> None:
    result = cli.invoke(app, ["doctor"])

    assert result.exit_code == 0, result.output
    assert "NOT FOUND" in result.output
    for row in ("Git", "Claude", "Codex", "Cursor Agent", "Antigravity", "Docker"):
        assert row in result.output
    assert "NOT INSTALLED" in result.output  # PTY host
    assert "Working Directory" in result.output


def test_agent_list_shows_every_executable(workspace: Path) -> None:
    result = cli.invoke(app, ["agent", "list"])

    assert result.exit_code == 0
    lines = [line.rstrip() for line in result.output.splitlines() if line.strip()]
    assert lines == [
        "claude       executable=claude",
        "codex        executable=codex",
        "cursor       executable=agent",
        "antigravity  executable=agy",
        "fake         executable=internal",
    ]


def test_agent_probe_of_the_fake_agent(workspace: Path) -> None:
    result = cli.invoke(app, ["agent", "probe", "fake"])

    assert result.exit_code == 0
    assert "AVAILABLE" in result.output
    assert "fake-agent 1.0" in result.output


def test_agent_probe_of_a_missing_cli(workspace: Path) -> None:
    result = cli.invoke(app, ["agent", "probe", "codex"])

    assert result.exit_code == 1
    assert "NOT FOUND" in result.output
    assert "agents.codex.executable" in result.output


def test_agent_probe_of_an_unknown_agent(workspace: Path) -> None:
    result = cli.invoke(app, ["agent", "probe", "gemini"])

    assert result.exit_code == 2
    assert "Unknown agent 'gemini'" in result.output
    assert "flowmarshal agent list" in result.output


def test_init_creates_the_directory(workspace: Path) -> None:
    result = cli.invoke(app, ["init"])

    assert result.exit_code == 0, result.output
    directory = project_config_dir(workspace)
    assert {path.name for path in directory.iterdir()} == {
        "project.yaml",
        "verification.yaml",
        "instructions.md",
        ".gitignore",
    }
    assert "created" in result.output


def test_init_does_not_overwrite_by_default(workspace: Path) -> None:
    cli.invoke(app, ["init"])
    target = project_config_dir(workspace) / "instructions.md"
    target.write_text("mio", encoding="utf-8")

    result = cli.invoke(app, ["init"])

    assert result.exit_code == 0
    assert target.read_text(encoding="utf-8") == "mio"
    assert "--force" in result.output


def test_init_force_overwrites(workspace: Path) -> None:
    cli.invoke(app, ["init"])
    target = project_config_dir(workspace) / "instructions.md"
    target.write_text("mio", encoding="utf-8")

    result = cli.invoke(app, ["init", "--force"])

    assert result.exit_code == 0
    assert target.read_text(encoding="utf-8") != "mio"
    assert "overwritten" in result.output


def test_config_show_without_any_file(workspace: Path) -> None:
    result = cli.invoke(app, ["config", "show"])

    assert result.exit_code == 0
    assert "not present" in result.output
    assert "Effective configuration" in result.output
    assert "flowmarshal init" in result.output


def test_config_show_merges_the_project_layer(
    workspace: Path, isolated_flowmarshal_home: Path
) -> None:
    isolated_flowmarshal_home.mkdir(parents=True, exist_ok=True)
    (isolated_flowmarshal_home / "config.yaml").write_text(
        "agents:\n  codex:\n    executable: codex\n    model: global-model\n",
        encoding="utf-8",
    )
    cli.invoke(app, ["init"])
    (project_config_dir(workspace) / "project.yaml").write_text(
        "project:\n  name: pedidos-api\n  base_branch: develop\n",
        encoding="utf-8",
    )

    result = cli.invoke(app, ["config", "show"])

    assert result.exit_code == 0
    assert "loaded" in result.output
    assert "pedidos-api" in result.output
    assert "develop" in result.output
    assert "global-model" in result.output


def test_an_invalid_configuration_exits_with_two(
    workspace: Path, isolated_flowmarshal_home: Path
) -> None:
    isolated_flowmarshal_home.mkdir(parents=True, exist_ok=True)
    (isolated_flowmarshal_home / "config.yaml").write_text(
        "agents:\n  gemini:\n    executable: gemini\n", encoding="utf-8"
    )

    result = cli.invoke(app, ["config", "show"])

    assert result.exit_code == 2
    assert "Error:" in result.output
    assert "gemini" in result.output


def test_init_then_config_show_round_trips(workspace: Path) -> None:
    """Whatever ``init`` writes must be loadable by ``config show``."""
    cli.invoke(app, ["init"])
    raw = (project_config_dir(workspace) / "project.yaml").read_text(encoding="utf-8")
    assert yaml.safe_load(raw)["project"]["name"] == workspace.name

    result = cli.invoke(app, ["config", "show"])

    assert result.exit_code == 0
    assert workspace.name in result.output
