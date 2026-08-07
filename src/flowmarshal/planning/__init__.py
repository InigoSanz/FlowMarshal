"""Pure planning logic: dependency analysis, validation and serialisation.

Like :mod:`flowmarshal.projection`, this package performs no I/O and knows
nothing about Typer, Rich or Git. Everything here is a function of its inputs,
which is what makes a plan's digest and its validation report reproducible.
"""

from __future__ import annotations

from flowmarshal.planning.dag import DependencyGraph, analyse_dependencies
from flowmarshal.planning.serializer import canonical_bytes, compute_digest
from flowmarshal.planning.validator import PlanValidator

__all__ = [
    "DependencyGraph",
    "PlanValidator",
    "analyse_dependencies",
    "canonical_bytes",
    "compute_digest",
]
