"""Dependency analysis: order, levels, cycles and unknown references."""

from __future__ import annotations

from flowmarshal.planning.dag import analyse_dependencies


def test_an_empty_plan_has_an_empty_graph() -> None:
    graph = analyse_dependencies([])

    assert graph.order == ()
    assert graph.levels == ()
    assert graph.depth == 0
    assert graph.is_acyclic
    assert graph.is_resolvable


def test_independent_assignments_form_one_level(planned_assignment_factory) -> None:
    graph = analyse_dependencies(
        [planned_assignment_factory("api"), planned_assignment_factory("web")]
    )

    assert graph.levels == (("api", "web"),)
    assert graph.is_fully_parallel
    assert not graph.is_fully_sequential
    assert graph.roots == ("api", "web")
    assert graph.leaves == ("api", "web")


def test_a_chain_produces_one_assignment_per_level(planned_assignment_factory) -> None:
    graph = analyse_dependencies(
        [
            planned_assignment_factory("schema"),
            planned_assignment_factory("api", depends_on=["schema"]),
            planned_assignment_factory("web", depends_on=["api"]),
        ]
    )

    assert graph.order == ("schema", "api", "web")
    assert graph.levels == (("schema",), ("api",), ("web",))
    assert graph.is_fully_sequential
    assert graph.depth == 3
    assert graph.roots == ("schema",)
    assert graph.leaves == ("web",)


def test_a_diamond_parallelises_the_middle(planned_assignment_factory) -> None:
    graph = analyse_dependencies(
        [
            planned_assignment_factory("schema"),
            planned_assignment_factory("api", depends_on=["schema"]),
            planned_assignment_factory("web", depends_on=["schema"]),
            planned_assignment_factory("docs", depends_on=["api", "web"]),
        ]
    )

    assert graph.levels == (("schema",), ("api", "web"), ("docs",))
    assert graph.depth == 3
    assert not graph.is_fully_parallel
    assert not graph.is_fully_sequential


def test_levels_follow_declaration_order_not_alphabetical(planned_assignment_factory) -> None:
    """The tiebreak preserves the author's ordering, and is stable across runs."""
    assignments = [
        planned_assignment_factory("zeta"),
        planned_assignment_factory("alpha"),
        planned_assignment_factory("mid"),
    ]

    first = analyse_dependencies(assignments)
    second = analyse_dependencies(assignments)

    assert first.levels == (("zeta", "alpha", "mid"),)
    assert first == second


def test_a_cycle_is_reported_as_a_path(planned_assignment_factory) -> None:
    graph = analyse_dependencies(
        [
            planned_assignment_factory("api", depends_on=["web"]),
            planned_assignment_factory("web", depends_on=["api"]),
        ]
    )

    assert not graph.is_acyclic
    assert graph.cycle is not None
    assert graph.cycle[0] == graph.cycle[-1]
    assert set(graph.cycle) == {"api", "web"}
    assert graph.order == ()


def test_a_cycle_downstream_of_a_root_still_leaves_the_root_visible(
    planned_assignment_factory,
) -> None:
    graph = analyse_dependencies(
        [
            planned_assignment_factory("schema"),
            planned_assignment_factory("api", depends_on=["schema", "web"]),
            planned_assignment_factory("web", depends_on=["api"]),
        ]
    )

    assert graph.roots == ("schema",)
    assert graph.cycle is not None
    assert set(graph.cycle) == {"api", "web"}


def test_an_unknown_dependency_is_reported_rather_than_raised(planned_assignment_factory) -> None:
    graph = analyse_dependencies([planned_assignment_factory("web", depends_on=["api", "schema"])])

    assert graph.missing == (("web", "api"), ("web", "schema"))
    assert not graph.is_resolvable
    # The rest of the graph is still analysed: the report says what it can.
    assert graph.is_acyclic
    assert graph.order == ("web",)
