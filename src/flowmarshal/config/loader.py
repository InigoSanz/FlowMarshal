"""Loading and merging of the YAML configuration layers."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from flowmarshal.config.merge import deep_merge
from flowmarshal.config.models import FlowMarshalConfig, default_agent_settings
from flowmarshal.config.paths import global_config_file, project_config_file
from flowmarshal.config.settings import RuntimeSettings
from flowmarshal.errors import ConfigurationError

__all__ = [
    "ConfigurationLoader",
    "ConfigurationSource",
    "LoadedConfiguration",
    "YamlConfigurationLoader",
]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ConfigurationSource:
    """One configuration layer and whether it contributed anything."""

    label: str
    path: Path
    exists: bool


@dataclass(frozen=True, slots=True)
class LoadedConfiguration:
    """The effective configuration plus the layers it came from."""

    config: FlowMarshalConfig
    sources: tuple[ConfigurationSource, ...]

    @property
    def existing_sources(self) -> tuple[ConfigurationSource, ...]:
        """Only the layers that were actually present on disk."""
        return tuple(source for source in self.sources if source.exists)


class ConfigurationLoader(ABC):
    """Produces the effective :class:`FlowMarshalConfig` for a project."""

    __slots__ = ()

    @abstractmethod
    def load(self, project_root: Path | None = None) -> LoadedConfiguration:
        """Build the effective configuration.

        Args:
            project_root: Repository root whose ``.flowmarshal/project.yaml`` is
                layered on top of the global file. ``None`` loads globals only.

        Raises:
            ConfigurationError: A layer is unreadable, is not a mapping, or the
                merged result fails validation.
        """


class YamlConfigurationLoader(ConfigurationLoader):
    """Reads ``config.yaml`` then ``project.yaml`` and validates the merge.

    Three layers, in increasing precedence:

    1. the built-in defaults (:func:`default_agent_settings`);
    2. ``%USERPROFILE%\\.flowmarshal\\config.yaml``;
    3. ``<repository>\\.flowmarshal\\project.yaml``.

    Merging is deep and key by key, so a project may override just
    ``agents.codex.model`` without restating the rest of the file - and,
    crucially, without wiping the four agents it did not mention. To take an
    agent out of play, set ``enabled: false`` rather than removing its entry.
    """

    __slots__ = ("_global_path",)

    def __init__(
        self,
        *,
        global_path: Path | None = None,
        settings: RuntimeSettings | None = None,
    ) -> None:
        """
        Args:
            global_path: Explicit path to the global file. Overrides ``settings``.
            settings: Environment-derived runtime settings.
        """
        self._global_path = global_path or global_config_file(settings)

    def load(self, project_root: Path | None = None) -> LoadedConfiguration:
        sources: list[ConfigurationSource] = []
        merged: dict[str, Any] = _defaults_layer()

        layers: list[tuple[str, Path]] = [("global", self._global_path)]
        if project_root is not None:
            layers.append(("project", project_config_file(project_root)))

        for label, path in layers:
            exists = path.is_file()
            sources.append(ConfigurationSource(label=label, path=path, exists=exists))
            if exists:
                merged = deep_merge(merged, _read_yaml_mapping(path))

        try:
            config = FlowMarshalConfig.model_validate(merged)
        except ValidationError as exc:
            logger.debug("Configuration validation failed", exc_info=True)
            raise ConfigurationError(
                "invalid configuration after merging global and project layers:\n"
                f"{_format_validation_error(exc)}\n"
                f"Layers: {', '.join(str(s.path) for s in sources if s.exists) or '(none)'}"
            ) from exc

        return LoadedConfiguration(config=config, sources=tuple(sources))


def _defaults_layer() -> dict[str, Any]:
    """The lowest layer: every known agent with its built-in settings."""
    return {
        "agents": {
            name: settings.model_dump() for name, settings in default_agent_settings().items()
        }
    }


def _read_yaml_mapping(path: Path) -> dict[str, Any]:
    """Read a YAML file that must contain a mapping (or be empty)."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigurationError(f"could not be read: {exc}", path=path) from exc

    try:
        parsed: object = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ConfigurationError(f"is not valid YAML: {exc}", path=path) from exc

    if parsed is None:
        return {}
    if not isinstance(parsed, Mapping):
        raise ConfigurationError(
            f"must contain a YAML mapping at the top level, found {type(parsed).__name__}",
            path=path,
        )
    return {str(key): value for key, value in parsed.items()}


def _format_validation_error(exc: ValidationError) -> str:
    lines: list[str] = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error["loc"]) or "<root>"
        lines.append(f"  - {location}: {error['msg']}")
    return "\n".join(lines)
