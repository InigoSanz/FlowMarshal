"""Well-known filesystem locations.

Two different notions of "global" are in play and they intentionally differ:

* the **global configuration** lives at ``%USERPROFILE%\\.flowmarshal\\config.yaml``
  because the user edits it by hand and expects it next to their other dotfiles;
* the **state/storage root** uses :mod:`platformdirs` (``%LOCALAPPDATA%\\FlowMarshal``)
  because worktrees, logs and caches are machine-local data, not settings.
"""

from __future__ import annotations

import os
from pathlib import Path

from platformdirs import user_data_dir

from flowmarshal.config.settings import RuntimeSettings

__all__ = [
    "GLOBAL_CONFIG_FILENAME",
    "INSTRUCTIONS_FILENAME",
    "PROJECT_CONFIG_FILENAME",
    "PROJECT_DIR_NAME",
    "VERIFICATION_FILENAME",
    "default_storage_root",
    "expand_path",
    "find_project_dir",
    "global_config_dir",
    "global_config_file",
    "project_config_dir",
    "project_config_file",
]

PROJECT_DIR_NAME = ".flowmarshal"
GLOBAL_CONFIG_FILENAME = "config.yaml"
PROJECT_CONFIG_FILENAME = "project.yaml"
VERIFICATION_FILENAME = "verification.yaml"
INSTRUCTIONS_FILENAME = "instructions.md"

_APP_NAME = "FlowMarshal"


def expand_path(value: str | Path) -> Path:
    """Expand ``%VAR%``, ``${VAR}`` and ``~`` and return an absolute path.

    ``project.yaml`` is allowed to contain ``"${LOCALAPPDATA}\\FlowMarshal"``, which
    is far more readable than a hardcoded user path.
    """
    text = os.path.expandvars(str(value))
    return Path(text).expanduser()


def global_config_dir(settings: RuntimeSettings | None = None) -> Path:
    """Directory holding the user-wide configuration."""
    resolved = settings or RuntimeSettings()
    if resolved.home is not None:
        return expand_path(resolved.home)
    return Path.home() / PROJECT_DIR_NAME


def global_config_file(settings: RuntimeSettings | None = None) -> Path:
    """Path of ``%USERPROFILE%\\.flowmarshal\\config.yaml`` (or its override)."""
    resolved = settings or RuntimeSettings()
    if resolved.config_file is not None:
        return expand_path(resolved.config_file)
    return global_config_dir(resolved) / GLOBAL_CONFIG_FILENAME


def default_storage_root(settings: RuntimeSettings | None = None) -> Path:
    """Machine-local data root, ``%LOCALAPPDATA%\\FlowMarshal`` on Windows.

    ``FLOWMARSHAL_STORAGE_ROOT`` overrides it. That override is not a
    convenience: on Windows :mod:`platformdirs` asks the Win32 API for the
    local app-data folder rather than reading ``%LOCALAPPDATA%``, so the
    environment variable alone cannot redirect where tasks are written.
    """
    resolved = settings or RuntimeSettings()
    if resolved.storage_root is not None:
        return expand_path(resolved.storage_root)
    return Path(user_data_dir(_APP_NAME, appauthor=False, roaming=False))


def project_config_dir(project_root: Path) -> Path:
    """The ``.flowmarshal`` directory of a project."""
    return project_root / PROJECT_DIR_NAME


def project_config_file(project_root: Path) -> Path:
    """The ``.flowmarshal/project.yaml`` file of a project."""
    return project_config_dir(project_root) / PROJECT_CONFIG_FILENAME


def find_project_dir(start: Path) -> Path | None:
    """Walk up from ``start`` looking for a ``.flowmarshal`` directory.

    Returns the *project root* (the parent of ``.flowmarshal``), or ``None``.
    """
    current = start.absolute()
    for candidate in (current, *current.parents):
        if (candidate / PROJECT_DIR_NAME).is_dir():
            return candidate
    return None
