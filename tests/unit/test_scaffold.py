"""``flowmarshal init`` scaffolding: content validity and overwrite policy."""

from __future__ import annotations

from pathlib import Path

import yaml

from flowmarshal.config.loader import YamlConfigurationLoader
from flowmarshal.config.paths import project_config_dir
from flowmarshal.config.scaffold import initialize_project
from flowmarshal.domain.verification import VerificationSuite

EXPECTED_FILES = {"project.yaml", "verification.yaml", "instructions.md", ".gitignore"}


def test_creates_every_file(path_with_spaces: Path) -> None:
    result = initialize_project(path_with_spaces)

    directory = project_config_dir(path_with_spaces)
    assert directory.is_dir()
    assert {path.name for path in directory.iterdir()} == EXPECTED_FILES
    assert {path.name for path in result.created} == EXPECTED_FILES
    assert result.skipped == ()
    assert result.overwritten == ()
    assert result.changed


def test_the_generated_project_yaml_is_valid_configuration(
    path_with_spaces: Path, tmp_path: Path
) -> None:
    """The scaffold must survive the loader, not merely be well-formed YAML."""
    initialize_project(path_with_spaces, base_branch="develop")

    loaded = YamlConfigurationLoader(global_path=tmp_path / "absent.yaml").load(path_with_spaces)

    assert loaded.config.project.name == path_with_spaces.name
    assert loaded.config.project.base_branch == "develop"
    assert loaded.config.defaults.coordinator == "claude"
    assert [source.label for source in loaded.existing_sources] == ["project"]


def test_the_generated_verification_yaml_is_valid(path_with_spaces: Path) -> None:
    initialize_project(path_with_spaces)

    raw = (project_config_dir(path_with_spaces) / "verification.yaml").read_text(encoding="utf-8")
    suite = VerificationSuite.model_validate(yaml.safe_load(raw))

    assert suite.version == 1
    assert suite.commands == []


def test_instructions_are_not_empty(path_with_spaces: Path) -> None:
    initialize_project(path_with_spaces)

    text = (project_config_dir(path_with_spaces) / "instructions.md").read_text(encoding="utf-8")

    assert text.startswith("# Instrucciones de proyecto")
    assert "verification.yaml" in text


def test_existing_files_are_kept_without_force(path_with_spaces: Path) -> None:
    initialize_project(path_with_spaces)
    target = project_config_dir(path_with_spaces) / "instructions.md"
    target.write_text("contenido escrito a mano", encoding="utf-8")

    result = initialize_project(path_with_spaces)

    assert target.read_text(encoding="utf-8") == "contenido escrito a mano"
    assert {path.name for path in result.skipped} == EXPECTED_FILES
    assert result.created == ()
    assert not result.changed


def test_force_overwrites_existing_files(path_with_spaces: Path) -> None:
    initialize_project(path_with_spaces)
    target = project_config_dir(path_with_spaces) / "instructions.md"
    target.write_text("contenido escrito a mano", encoding="utf-8")

    result = initialize_project(path_with_spaces, force=True)

    assert target.read_text(encoding="utf-8") != "contenido escrito a mano"
    assert {path.name for path in result.overwritten} == EXPECTED_FILES
    assert result.skipped == ()
    assert result.changed


def test_a_partially_initialised_directory_is_completed(path_with_spaces: Path) -> None:
    directory = project_config_dir(path_with_spaces)
    directory.mkdir(parents=True)
    (directory / "project.yaml").write_text("version: 1\n", encoding="utf-8")

    result = initialize_project(path_with_spaces)

    assert {path.name for path in result.skipped} == {"project.yaml"}
    assert {path.name for path in result.created} == EXPECTED_FILES - {"project.yaml"}


def test_files_use_lf_endings(path_with_spaces: Path) -> None:
    """Identical bytes whether written from CMD, PowerShell or CI."""
    initialize_project(path_with_spaces)

    raw = (project_config_dir(path_with_spaces) / "project.yaml").read_bytes()

    assert b"\r\n" not in raw
