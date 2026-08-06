"""Shared fixtures.

Two invariants hold for the whole suite:

* no test ever reads the developer's real ``%USERPROFILE%\\.flowmarshal``;
* no test ever launches ``claude``, ``codex``, ``agent`` or ``agy``.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from flowmarshal.agents.base import ExecutableResolver
from flowmarshal.config.models import AgentSettings, FlowMarshalConfig
from flowmarshal.processes.executables import ResolvedExecutable

FIXTURES_DIR = Path(__file__).parent / "fixtures"

#: Directory name exercising the Windows path handling we care about.
DIRECTORY_WITH_SPACES = "Repositorio Personal"


@pytest.fixture(autouse=True)
def isolated_flowmarshal_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch) -> Path:
    """Point the global configuration at a throwaway directory."""
    home = tmp_path_factory.mktemp("flowmarshal-home")
    monkeypatch.setenv("FLOWMARSHAL_HOME", str(home))
    monkeypatch.delenv("FLOWMARSHAL_CONFIG_FILE", raising=False)
    return home


@pytest.fixture(autouse=True)
def wide_console(monkeypatch) -> None:
    """Stop Rich from wrapping output, so assertions can match whole lines."""
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setenv("TERM", "dumb")


@pytest.fixture
def fixtures_dir() -> Path:
    """Directory holding the checked-in YAML fixtures."""
    return FIXTURES_DIR


@pytest.fixture
def path_with_spaces(tmp_path: Path) -> Path:
    """A directory whose name contains a space, created for the test."""
    target = tmp_path / DIRECTORY_WITH_SPACES
    target.mkdir()
    return target


@pytest.fixture
def default_config() -> FlowMarshalConfig:
    """The configuration FlowMarshal uses when no file exists."""
    return FlowMarshalConfig()


@pytest.fixture
def git_available() -> bool:
    """Whether a real ``git`` executable is on PATH."""
    return shutil.which("git") is not None


@pytest.fixture
def resolver_factory():
    """Build an executable resolver backed by a dict instead of the real PATH.

    Keeping PATH out of unit tests is what makes them deterministic on a
    machine where some of the agent CLIs happen to be installed.
    """

    def build(available: dict[str, str] | None = None) -> ExecutableResolver:
        table = available or {}

        def resolve(name: str) -> ResolvedExecutable | None:
            target = table.get(name)
            if target is None:
                return None
            return ResolvedExecutable(requested=name, path=Path(target))

        return resolve

    return build


@pytest.fixture
def settings_factory():
    """Build an ``AgentSettings`` with test-friendly defaults."""

    def build(**overrides: object) -> AgentSettings:
        values: dict[str, object] = {"executable": "fake-cli"}
        values.update(overrides)
        return AgentSettings(**values)

    return build
