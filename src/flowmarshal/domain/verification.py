"""Verification suite model.

Phase 1 only generates and validates ``.flowmarshal/verification.yaml``; the
engine that executes it arrives in phase 7. Having the model now means the
scaffolded file is checked rather than assumed to be well-formed.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["VerificationCommand", "VerificationSuite"]


class VerificationCommand(BaseModel):
    """One verification step, expressed as an argument list."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    command: list[str] = Field(min_length=1)
    working_directory: Path | None = None
    timeout_seconds: float = Field(default=600.0, gt=0)
    expected_exit_code: int = 0
    blocking: bool = True
    """When true, a failure blocks task completion."""


class VerificationSuite(BaseModel):
    """The full contents of ``.flowmarshal/verification.yaml``."""

    model_config = ConfigDict(extra="forbid")

    version: int = 1
    commands: list[VerificationCommand] = Field(default_factory=list)
