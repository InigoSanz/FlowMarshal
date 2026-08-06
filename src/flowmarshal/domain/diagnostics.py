"""Diagnostic contracts used by ``flowmarshal doctor``.

A check reports a status, never raises for a missing tool, and never aborts the
rest of the run.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum

__all__ = ["CheckResult", "CheckStatus", "DiagnosticCheck"]


class CheckStatus(StrEnum):
    """Severity of a single diagnostic result."""

    OK = "ok"
    INFO = "info"
    WARNING = "warning"
    NOT_FOUND = "not_found"
    NOT_INSTALLED = "not_installed"
    ERROR = "error"

    @property
    def label(self) -> str:
        """Uppercase label rendered in the doctor table."""
        return self.value.replace("_", " ").upper()

    @property
    def is_failure(self) -> bool:
        """Only ``ERROR`` makes ``flowmarshal doctor`` exit non-zero.

        A missing optional tool is information, not a failure: doctor exists
        precisely to report it.
        """
        return self is CheckStatus.ERROR


@dataclass(frozen=True, slots=True)
class CheckResult:
    """Outcome of one diagnostic check."""

    name: str
    status: CheckStatus
    detail: str = ""


class DiagnosticCheck(ABC):
    """A single, independently runnable diagnostic."""

    __slots__ = ()

    @property
    @abstractmethod
    def name(self) -> str:
        """Row label shown in the doctor table."""

    @abstractmethod
    async def run(self) -> CheckResult:
        """Execute the check. Must not raise for an absent tool."""
