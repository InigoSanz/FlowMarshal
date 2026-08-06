"""Executable resolution, including the Windows-specific cases."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from flowmarshal.processes.executables import resolve_executable

windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows-specific resolution")


def test_resolves_an_absolute_path() -> None:
    resolved = resolve_executable(sys.executable)

    assert resolved is not None
    assert resolved.path == Path(sys.executable).absolute()
    assert resolved.requested == sys.executable


def test_returns_none_for_a_missing_command() -> None:
    assert resolve_executable("flowmarshal-command-that-does-not-exist") is None


@pytest.mark.parametrize("name", ["", "   ", "\t"])
def test_returns_none_for_a_blank_name(name: str) -> None:
    assert resolve_executable(name) is None


def test_search_path_overrides_the_environment(tmp_path: Path) -> None:
    tool = tmp_path / ("tool.exe" if os.name == "nt" else "tool")
    tool.write_bytes(b"")
    tool.chmod(0o755)

    assert resolve_executable("tool", search_path=str(tmp_path)) is not None
    assert resolve_executable("tool", search_path=str(tmp_path / "empty")) is None


@windows_only
def test_resolves_a_cmd_script_in_a_directory_with_spaces(path_with_spaces: Path) -> None:
    """``npm.cmd`` and ``mvnw.cmd`` live in paths like ``C:\\Program Files\\...``."""
    script = path_with_spaces / "build tool.cmd"
    script.write_text("@echo off\r\necho hi\r\n", encoding="utf-8")

    resolved = resolve_executable("build tool", search_path=str(path_with_spaces))

    assert resolved is not None
    assert resolved.path == script.absolute()
    assert resolved.is_batch_script
    assert " " in str(resolved.path)


@windows_only
def test_pathext_is_honoured_without_an_explicit_extension(path_with_spaces: Path) -> None:
    (path_with_spaces / "runner.bat").write_text("@echo off\r\n", encoding="utf-8")

    resolved = resolve_executable("runner", search_path=str(path_with_spaces))

    assert resolved is not None
    assert resolved.path.suffix.lower() == ".bat"
    assert resolved.is_batch_script


@windows_only
def test_exe_is_not_reported_as_a_batch_script() -> None:
    resolved = resolve_executable(sys.executable)

    assert resolved is not None
    assert not resolved.is_batch_script
