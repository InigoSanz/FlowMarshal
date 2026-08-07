"""Dependency analysis for a plan.

Kahn's algorithm with a stable tiebreak, written out rather than pulled from a
graph library: the whole thing is forty lines, and a dependency that ships a
C extension to compute a topological sort of eight nodes would be poor value.

Determinism matters here. The order and the levels appear in ``plan show`` and
in the approved event, so the same plan must always produce the same answer.
The tiebreak is declaration order, which preserves the author's intent instead
of imposing alphabetical order on it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from flowmarshal.domain.plans import PlannedAssignment

__all__ = ["DependencyGraph", "analyse_dependencies"]


@dataclass(frozen=True, slots=True)
class DependencyGraph:
    """The shape of a plan's dependencies."""

    order: tuple[str, ...] = ()
    """Topological order. Empty when a cycle makes one impossible."""

    levels: tuple[tuple[str, ...], ...] = ()
    """Assignments that may run at the same time, level by level."""

    roots: tuple[str, ...] = ()
    """Assignments with no dependencies."""

    leaves: tuple[str, ...] = ()
    """Assignments nothing depends on."""

    cycle: tuple[str, ...] | None = None
    """One cycle, when the graph has any."""

    missing: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    """``(assignment, unknown dependency)`` pairs."""

    @property
    def is_acyclic(self) -> bool:
        """True when a topological order exists."""
        return self.cycle is None

    @property
    def is_resolvable(self) -> bool:
        """True when every dependency exists and there is no cycle."""
        return self.is_acyclic and not self.missing

    @property
    def depth(self) -> int:
        """Number of levels; ``1`` when everything can run at once."""
        return len(self.levels)

    @property
    def is_fully_parallel(self) -> bool:
        """True when no assignment waits for another."""
        return self.depth <= 1

    @property
    def is_fully_sequential(self) -> bool:
        """True when every level holds exactly one assignment."""
        return bool(self.levels) and all(len(level) == 1 for level in self.levels)


def analyse_dependencies(assignments: Sequence[PlannedAssignment]) -> DependencyGraph:
    """Compute order, levels, roots, leaves and any cycle.

    Unknown dependencies are reported rather than raised: the validator turns
    them into a located error message, which is far more useful than a
    traceback.
    """
    if not assignments:
        return DependencyGraph()

    positions = {item.key: index for index, item in enumerate(assignments)}
    known = set(positions)

    missing: list[tuple[str, str]] = []
    edges: dict[str, list[str]] = {}
    for item in assignments:
        resolved: list[str] = []
        for dependency in item.depends_on:
            if dependency in known:
                resolved.append(dependency)
            else:
                missing.append((item.key, dependency))
        edges[item.key] = resolved

    dependents: dict[str, list[str]] = {key: [] for key in known}
    remaining = {key: len(values) for key, values in edges.items()}
    for key, values in edges.items():
        for dependency in values:
            dependents[dependency].append(key)

    order: list[str] = []
    levels: list[tuple[str, ...]] = []
    ready = sorted(
        (key for key, count in remaining.items() if count == 0), key=positions.__getitem__
    )

    while ready:
        levels.append(tuple(ready))
        order.extend(ready)
        following: list[str] = []
        for key in ready:
            for dependent in dependents[key]:
                remaining[dependent] -= 1
                if remaining[dependent] == 0:
                    following.append(dependent)
        ready = sorted(following, key=positions.__getitem__)

    if len(order) != len(known):
        # Whatever never reached zero in-degree is part of, or downstream of,
        # a cycle. Walking it gives the user something concrete to look at.
        stuck = {key for key, count in remaining.items() if count > 0}
        return DependencyGraph(
            roots=tuple(sorted((k for k in known if not edges[k]), key=positions.__getitem__)),
            cycle=_find_cycle(edges, stuck, positions),
            missing=tuple(missing),
        )

    roots = tuple(key for key in order if not edges[key])
    leaves = tuple(key for key in order if not dependents[key])

    return DependencyGraph(
        order=tuple(order),
        levels=tuple(levels),
        roots=roots,
        leaves=leaves,
        cycle=None,
        missing=tuple(missing),
    )


def _find_cycle(
    edges: dict[str, list[str]], candidates: set[str], positions: dict[str, int]
) -> tuple[str, ...]:
    """Return one cycle among ``candidates``, as a path that returns to its start."""
    for start in sorted(candidates, key=positions.__getitem__):
        path: list[str] = []
        seen: set[str] = set()
        current = start
        while current in candidates and current not in seen:
            seen.add(current)
            path.append(current)
            following = [item for item in edges[current] if item in candidates]
            if not following:
                break
            current = sorted(following, key=positions.__getitem__)[0]
        if current in path:
            return (*path[path.index(current) :], current)
    return tuple(sorted(candidates, key=positions.__getitem__))
