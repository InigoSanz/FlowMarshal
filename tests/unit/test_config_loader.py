"""Configuration layering and validation."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from flowmarshal.config.loader import YamlConfigurationLoader
from flowmarshal.config.models import FlowMarshalConfig
from flowmarshal.config.paths import project_config_file
from flowmarshal.errors import ConfigurationError


def write_project_config(project_root: Path, content: str) -> Path:
    target = project_config_file(project_root)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def test_defaults_apply_when_no_file_exists(tmp_path: Path) -> None:
    loader = YamlConfigurationLoader(global_path=tmp_path / "config.yaml")

    loaded = loader.load()

    assert loaded.config == FlowMarshalConfig()
    assert loaded.existing_sources == ()
    assert loaded.sources[0].label == "global"
    assert loaded.sources[0].exists is False


def test_global_layer_is_applied(tmp_path: Path, fixtures_dir: Path) -> None:
    global_path = tmp_path / "config.yaml"
    shutil.copy(fixtures_dir / "config" / "global_config.yaml", global_path)

    loaded = YamlConfigurationLoader(global_path=global_path).load()

    assert loaded.config.agents["claude"].model == "global-claude-model"
    assert loaded.config.defaults.coordinator == "claude"
    assert len(loaded.existing_sources) == 1


def test_project_layer_overrides_the_global_one(
    tmp_path: Path, fixtures_dir: Path, path_with_spaces: Path
) -> None:
    global_path = tmp_path / "config.yaml"
    shutil.copy(fixtures_dir / "config" / "global_config.yaml", global_path)
    write_project_config(
        path_with_spaces,
        (fixtures_dir / "config" / "project_config.yaml").read_text(encoding="utf-8"),
    )

    loaded = YamlConfigurationLoader(global_path=global_path).load(path_with_spaces)
    config = loaded.config

    # Overridden by the project layer.
    assert config.agents["codex"].model == "project-codex-model"
    assert config.agents["cursor"].executable == "cursor-agent"
    assert config.defaults.coordinator == "codex"
    assert config.project.name == "pedidos-api"
    assert config.project.base_branch == "develop"

    # Inherited from the global layer: the merge is deep, not a replacement.
    assert config.agents["codex"].executable == "codex"
    assert config.agents["claude"].model == "global-claude-model"
    assert config.defaults.integration_agent == "codex"

    assert [source.label for source in loaded.existing_sources] == ["global", "project"]


def test_project_layer_alone_still_validates(path_with_spaces: Path, tmp_path: Path) -> None:
    write_project_config(path_with_spaces, "project:\n  base_branch: release\n")

    loaded = YamlConfigurationLoader(global_path=tmp_path / "missing.yaml").load(path_with_spaces)

    assert loaded.config.project.base_branch == "release"
    assert loaded.config.agents["cursor"].executable == "agent"


def test_an_empty_file_is_treated_as_no_overrides(tmp_path: Path) -> None:
    global_path = tmp_path / "config.yaml"
    global_path.write_text("# only a comment\n", encoding="utf-8")

    assert YamlConfigurationLoader(global_path=global_path).load().config == FlowMarshalConfig()


def test_invalid_yaml_is_reported_with_its_path(tmp_path: Path) -> None:
    global_path = tmp_path / "config.yaml"
    global_path.write_text("agents: [unclosed\n", encoding="utf-8")

    with pytest.raises(ConfigurationError) as excinfo:
        YamlConfigurationLoader(global_path=global_path).load()

    assert str(global_path) in str(excinfo.value)
    assert "not valid YAML" in str(excinfo.value)


def test_a_non_mapping_document_is_rejected(tmp_path: Path) -> None:
    global_path = tmp_path / "config.yaml"
    global_path.write_text("- claude\n- codex\n", encoding="utf-8")

    with pytest.raises(ConfigurationError) as excinfo:
        YamlConfigurationLoader(global_path=global_path).load()

    assert "mapping" in str(excinfo.value)


def test_invalid_values_are_reported_field_by_field(tmp_path: Path, fixtures_dir: Path) -> None:
    global_path = tmp_path / "config.yaml"
    shutil.copy(fixtures_dir / "config" / "invalid_config.yaml", global_path)

    with pytest.raises(ConfigurationError) as excinfo:
        YamlConfigurationLoader(global_path=global_path).load()

    message = str(excinfo.value)
    assert "agents" in message
    assert "gemini" in message
    assert str(global_path) in message


def test_an_unknown_top_level_key_is_rejected(tmp_path: Path) -> None:
    global_path = tmp_path / "config.yaml"
    global_path.write_text("orchestrator:\n  mode: parallel\n", encoding="utf-8")

    with pytest.raises(ConfigurationError) as excinfo:
        YamlConfigurationLoader(global_path=global_path).load()

    assert "orchestrator" in str(excinfo.value)


def test_defaults_must_reference_a_configured_agent(tmp_path: Path) -> None:
    global_path = tmp_path / "config.yaml"
    global_path.write_text("defaults:\n  coordinator: gemini\n", encoding="utf-8")

    with pytest.raises(ConfigurationError) as excinfo:
        YamlConfigurationLoader(global_path=global_path).load()

    assert "defaults.coordinator" in str(excinfo.value)
    assert "gemini" in str(excinfo.value)


def test_out_of_range_values_are_rejected(tmp_path: Path) -> None:
    global_path = tmp_path / "config.yaml"
    global_path.write_text(
        "agents:\n  claude:\n    executable: claude\n    probe_timeout_seconds: -5\n",
        encoding="utf-8",
    )

    with pytest.raises(ConfigurationError) as excinfo:
        YamlConfigurationLoader(global_path=global_path).load()

    assert "agents.claude.probe_timeout_seconds" in str(excinfo.value)


def test_overriding_one_agent_keeps_the_others(tmp_path: Path) -> None:
    """Built-in defaults are the lowest layer, not a fallback for the whole key."""
    global_path = tmp_path / "config.yaml"
    global_path.write_text("agents:\n  cursor:\n    executable: cursor-agent\n", encoding="utf-8")

    config = YamlConfigurationLoader(global_path=global_path).load().config

    assert config.agents["cursor"].executable == "cursor-agent"
    assert set(config.agents) == {"claude", "codex", "cursor", "antigravity", "fake"}
    assert config.agents["claude"].executable == "claude"
    assert config.agents["fake"].version_args == []


def test_an_empty_agents_mapping_is_a_no_op(tmp_path: Path) -> None:
    """``flowmarshal init`` writes ``agents: {}``; it must not wipe the defaults."""
    global_path = tmp_path / "config.yaml"
    global_path.write_text("agents: {}\n", encoding="utf-8")

    config = YamlConfigurationLoader(global_path=global_path).load().config

    assert set(config.agents) == {"claude", "codex", "cursor", "antigravity", "fake"}


def test_an_agent_is_taken_out_of_play_by_disabling_it(tmp_path: Path) -> None:
    global_path = tmp_path / "config.yaml"
    global_path.write_text("agents:\n  antigravity:\n    enabled: false\n", encoding="utf-8")

    config = YamlConfigurationLoader(global_path=global_path).load().config

    assert config.agents["antigravity"].enabled is False
    assert config.agents["antigravity"].executable == "agy"


def test_environment_variables_are_expanded_in_paths(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData Local"))
    global_path = tmp_path / "config.yaml"
    global_path.write_text('storage:\n  root: "${LOCALAPPDATA}\\\\FlowMarshal"\n', encoding="utf-8")

    config = YamlConfigurationLoader(global_path=global_path).load().config

    assert config.storage.root == Path(tmp_path / "AppData Local" / "FlowMarshal")


def test_the_project_layer_is_skipped_without_a_project_root(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    global_path = tmp_path / "config.yaml"
    shutil.copy(fixtures_dir / "config" / "global_config.yaml", global_path)

    loaded = YamlConfigurationLoader(global_path=global_path).load(None)

    assert [source.label for source in loaded.sources] == ["global"]
