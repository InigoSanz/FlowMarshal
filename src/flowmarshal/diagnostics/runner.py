"""Assembling and executing the ``doctor`` check list."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence

from flowmarshal.agents.base import ExecutableResolver
from flowmarshal.diagnostics.checks import (
    AgentCheck,
    DockerComposeCheck,
    ExecutableCheck,
    GitBranchCheck,
    GitPendingChangesCheck,
    GitRemoteCheck,
    GitRepositoryCheck,
    OperatingSystemCheck,
    PtyHostCheck,
    PythonVersionCheck,
    WorkingDirectoryCheck,
)
from flowmarshal.diagnostics.context import DiagnosticContext
from flowmarshal.domain.diagnostics import CheckResult, CheckStatus, DiagnosticCheck
from flowmarshal.processes.executables import resolve_executable

__all__ = ["build_default_checks", "run_checks"]

logger = logging.getLogger(__name__)


def build_default_checks(
    context: DiagnosticContext,
    *,
    resolver: ExecutableResolver = resolve_executable,
) -> tuple[DiagnosticCheck, ...]:
    """Build the standard check list, in display order.

    Agent rows come from the registry rather than a hardcoded list, so a
    project that renames ``agents.cursor.executable`` sees the change here.
    """
    checks: list[DiagnosticCheck] = [
        OperatingSystemCheck(),
        PythonVersionCheck(),
        WorkingDirectoryCheck(context.cwd),
        ExecutableCheck("Git", "git", context, resolver=resolver),
    ]
    checks.extend(AgentCheck(adapter) for adapter in context.registry.external())
    checks.extend(
        [
            ExecutableCheck("Docker", "docker", context, resolver=resolver),
            DockerComposeCheck(context, resolver=resolver),
            PtyHostCheck(context),
            GitRepositoryCheck(context),
            GitBranchCheck(context),
            GitRemoteCheck(context),
            GitPendingChangesCheck(context),
        ]
    )
    return tuple(checks)


async def run_checks(checks: Sequence[DiagnosticCheck]) -> tuple[CheckResult, ...]:
    """Run every check concurrently and return results in declaration order.

    A check that raises is reported as an ``ERROR`` row with its context logged;
    it never aborts the rest of the run. ``asyncio.gather`` preserves ordering,
    so the output stays deterministic.
    """
    outcomes = await asyncio.gather(
        *(check.run() for check in checks),
        return_exceptions=True,
    )

    results: list[CheckResult] = []
    for check, outcome in zip(checks, outcomes, strict=True):
        if isinstance(outcome, BaseException):
            logger.error("Diagnostic %r failed", check.name, exc_info=outcome)
            results.append(
                CheckResult(
                    check.name,
                    CheckStatus.ERROR,
                    f"{type(outcome).__name__}: {outcome}",
                )
            )
        else:
            results.append(outcome)
    return tuple(results)
