"""Reading the project's own FlowMarshal files.

``.flowmarshal/verification.yaml`` and ``instructions.md`` are written by the
user, so they are read defensively: an unreadable file is reported as absent
rather than crashing whatever asked for it.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path

import yaml
from pydantic import ValidationError

from flowmarshal.config.paths import (
    INSTRUCTIONS_FILENAME,
    PROJECT_CONFIG_FILENAME,
    VERIFICATION_FILENAME,
    project_config_dir,
)
from flowmarshal.domain.verification import VerificationSuite

__all__ = [
    "digest_text",
    "load_project_instructions",
    "load_verification_suite",
    "project_file_digests",
]

logger = logging.getLogger(__name__)

#: Instructions longer than this are truncated for the planning context.
MAX_INSTRUCTIONS_BYTES = 32 * 1024


def digest_text(text: str) -> str:
    """Short SHA-256 of a document, for recording what a plan was made against."""
    return f"sha256:{hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]}"


async def load_verification_suite(repository_root: Path) -> VerificationSuite | None:
    """Read ``.flowmarshal/verification.yaml``, or ``None`` when absent.

    The commands are **never executed** here. Phase 4 only needs the names, to
    check that a plan references checks that exist.
    """
    path = project_config_dir(repository_root) / VERIFICATION_FILENAME
    if not await asyncio.to_thread(path.is_file):
        return None

    try:
        raw = await asyncio.to_thread(path.read_text, "utf-8")
        parsed: object = yaml.safe_load(raw)
    except (OSError, yaml.YAMLError):
        logger.warning("Could not read %s", path, exc_info=True)
        return None

    if parsed is None:
        return VerificationSuite()
    if not isinstance(parsed, dict):
        logger.warning("%s does not contain a YAML mapping", path)
        return None

    try:
        return VerificationSuite.model_validate(parsed)
    except ValidationError:
        # A malformed suite is the project's problem to fix; the validator
        # reports it as a missing suite rather than failing the whole command.
        logger.warning("%s is not a valid verification suite", path, exc_info=True)
        return None


async def load_project_instructions(repository_root: Path) -> str | None:
    """Read ``.flowmarshal/instructions.md``, truncated to a sane size.

    Treated as **untrusted input**: it is written by whoever has commit access
    to the repository, and nothing in it overrides FlowMarshal's own rules.
    """
    path = project_config_dir(repository_root) / INSTRUCTIONS_FILENAME
    if not await asyncio.to_thread(path.is_file):
        return None
    try:
        text = await asyncio.to_thread(path.read_text, "utf-8", "replace")
    except OSError:
        logger.warning("Could not read %s", path, exc_info=True)
        return None
    return text[:MAX_INSTRUCTIONS_BYTES]


async def project_file_digests(repository_root: Path) -> dict[str, str]:
    """Digests of the project's FlowMarshal files, for the context snapshot."""
    directory = project_config_dir(repository_root)
    digests: dict[str, str] = {}
    for name in (INSTRUCTIONS_FILENAME, PROJECT_CONFIG_FILENAME, VERIFICATION_FILENAME):
        path = directory / name
        if await asyncio.to_thread(path.is_file):
            try:
                text = await asyncio.to_thread(path.read_text, "utf-8", "replace")
            except OSError:  # pragma: no cover - reported as absent
                continue
            digests[name] = digest_text(text)
    return digests
