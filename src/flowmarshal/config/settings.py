"""Runtime settings read from the environment.

These are *machine* knobs (where FlowMarshal keeps its files), deliberately kept
apart from the YAML configuration, which describes *project* intent.
"""

from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

__all__ = ["RuntimeSettings"]


class RuntimeSettings(BaseSettings):
    """Environment overrides, all prefixed with ``FLOWMARSHAL_``.

    Examples:
        ``FLOWMARSHAL_HOME=D:\\flowmarshal-home`` moves the global configuration
        directory, which is what the test suite uses to stay off the real
        ``%USERPROFILE%``.
    """

    model_config = SettingsConfigDict(
        env_prefix="FLOWMARSHAL_",
        extra="ignore",
        frozen=True,
    )

    home: Path | None = None
    """Overrides ``%USERPROFILE%\\.flowmarshal`` as the global config directory."""

    config_file: Path | None = None
    """Overrides the full path of the global ``config.yaml``."""

    storage_root: Path | None = None
    """Overrides ``%LOCALAPPDATA%\\FlowMarshal`` as the data root.

    Necessary as well as useful: on Windows :mod:`platformdirs` resolves the
    local app-data folder through the Win32 API, not through ``%LOCALAPPDATA%``,
    so setting that variable does *not* redirect it. The test suite relies on
    this override to stay off the developer's real machine, and it is equally
    handy for keeping tasks on a different drive.
    """
