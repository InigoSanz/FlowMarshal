"""End-to-end CLI tests for planning, approval and assignment distribution."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from flowmarshal.cli.app import app
from flowmarshal.storage.layout import StorageLayout

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

cli = CliRunner()

TASK_ID_PATTERN = re.compile(r"FM-\d{8}-[0-9A-Z]{8}")
PLAN_ID_PATTERN = re.compile(r"PLAN-[0-9A-Z]{8}")
ASSIGNMENT_ID_PATTERN = re.compile(r"ASG-[0-9A-Z]{8}")


@pytest.fixture
def workspace(
    git_repository: Path, verification_suite_file, unreachable_real_agents, monkeypatch
) -> Path:
    """A repository with a verification suite, as the process cwd.

    The real agents are pointed at executables that cannot exist: this file
    exercises the CLI through its real composition root, and the developer
    running it may well have ``claude`` installed and authenticated.
    """
    verification_suite_file(git_repository, "tests")
    unreachable_real_agents(git_repository)
    monkeypatch.chdir(git_repository)
    return git_repository


@pytest.fixture
def storage(isolated_storage_root: Path) -> StorageLayout:
    return StorageLayout(root=isolated_storage_root)


def create_task(*criteria: str) -> str:
    arguments = ["task", "create", "Gestion de devoluciones"]
    for item in criteria or ("La operacion se persiste", "Existen pruebas"):
        arguments += ["--acceptance", item]
    result = cli.invoke(app, arguments)
    assert result.exit_code == 0, result.output
    match = TASK_ID_PATTERN.search(result.output)
    assert match is not None
    return match.group(0)


def generate_plan(task_id: str, *extra: str) -> str:
    result = cli.invoke(app, ["plan", "generate", task_id, *extra])
    assert result.exit_code == 0, result.output
    match = PLAN_ID_PATTERN.search(result.output)
    assert match is not None
    return match.group(0)


def state_of(storage: StorageLayout, task_id: str) -> dict:
    return yaml.safe_load(storage.task(task_id).state_file.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# plan generate / import
# --------------------------------------------------------------------------- #


def test_plan_generate_creates_a_proposal_and_says_so(workspace, storage) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["plan", "generate", task_id])

    assert result.exit_code == 0, result.output
    assert "revision 1" in result.output
    assert "Nothing has been created yet" in result.output
    assert "plan approve" in result.output
    assert state_of(storage, task_id)["assignments"] == []


def test_plan_generate_with_an_agent_that_cannot_plan(workspace) -> None:
    """A coordinator whose CLI is not installed cannot plan, and says so.

    Phase 5 gave the real adapters the planning contract; whether a given
    machine can use it is decided by the probe, not by the contract.
    """
    task_id = create_task()

    result = cli.invoke(app, ["plan", "generate", task_id, "--coordinator", "claude"])

    assert result.exit_code == 2
    assert "does not provide managed planning yet" in result.output


def test_all_agents_and_named_agents_cannot_be_combined(workspace) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["plan", "generate", task_id, "--agents", "all", "--agent", "fake"])

    assert result.exit_code == 2
    assert "cannot be combined" in result.output


def test_agents_only_accepts_all(workspace) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["plan", "generate", task_id, "--agents", "fake"])

    assert result.exit_code == 2
    assert "only accepts 'all'" in result.output


def test_plan_import_reports_the_validation_of_the_file(workspace, plan_fixture) -> None:
    task_id = create_task()
    path = plan_fixture("valid-hybrid.yaml", task_id)

    result = cli.invoke(app, ["plan", "import", task_id, "--file", str(path)])

    assert result.exit_code == 0, result.output
    assert "assignments  3" in result.output
    assert "No issues found" in result.output


def test_plan_import_rejects_a_file_that_is_not_a_plan(workspace, plan_fixture) -> None:
    task_id = create_task()
    path = plan_fixture("invalid-schema.yaml", task_id)

    result = cli.invoke(app, ["plan", "import", task_id, "--file", str(path)])

    assert result.exit_code == 2
    assert "not a valid plan" in result.output


# --------------------------------------------------------------------------- #
# plan list / show / graph / validate
# --------------------------------------------------------------------------- #


def test_plan_list_and_show(workspace, plan_fixture) -> None:
    task_id = create_task()
    path = plan_fixture("valid-hybrid.yaml", task_id)
    cli.invoke(app, ["plan", "import", task_id, "--file", str(path)])
    plan_id = PLAN_ID_PATTERN.search(cli.invoke(app, ["plan", "list", task_id]).output).group(0)

    listed = cli.invoke(app, ["plan", "list", task_id])
    shown = cli.invoke(app, ["plan", "show", task_id, "--plan", plan_id])

    assert listed.exit_code == 0
    assert "PROPOSED" in listed.output
    assert shown.exit_code == 0, shown.output
    assert "Assignments" in shown.output
    assert "docs" in shown.output
    assert "Level 0" in shown.output
    assert "AC-001" in shown.output
    assert "Context snapshot" in shown.output


def test_plan_show_refuses_a_revision_that_does_not_exist(workspace) -> None:
    task_id = create_task()
    plan_id = generate_plan(task_id)

    result = cli.invoke(app, ["plan", "show", task_id, "--plan", plan_id, "--revision", "5"])

    assert result.exit_code == 2
    assert "no revision 5" in result.output


def test_plan_graph_shows_the_parallel_levels(workspace, plan_fixture) -> None:
    task_id = create_task()
    path = plan_fixture("valid-hybrid.yaml", task_id)
    plan_id = PLAN_ID_PATTERN.search(
        cli.invoke(app, ["plan", "import", task_id, "--file", str(path)]).output
    ).group(0)

    result = cli.invoke(app, ["plan", "graph", task_id, "--plan", plan_id])

    assert result.exit_code == 0, result.output
    assert "Level 0" in result.output
    assert "Level 1" in result.output
    # Rich reads "[fake]" as a style tag and swallows it, so the agent is
    # parenthesised. This asserts the name actually reaches the terminal.
    assert "(fake)" in result.output


def test_plan_validate_exits_non_zero_when_there_are_errors(workspace, plan_fixture) -> None:
    task_id = create_task()
    path = plan_fixture("invalid-cycle.yaml", task_id)
    plan_id = PLAN_ID_PATTERN.search(
        cli.invoke(app, ["plan", "import", task_id, "--file", str(path)]).output
    ).group(0)

    result = cli.invoke(app, ["plan", "validate", task_id, "--plan", plan_id])

    assert result.exit_code == 1
    assert "DEPENDENCY_CYCLE" in result.output


def test_plan_validate_strict_treats_warnings_as_failures(workspace, plan_fixture) -> None:
    task_id = create_task()
    path = plan_fixture("warning-uncertain-overlap.yaml", task_id)
    plan_id = PLAN_ID_PATTERN.search(
        cli.invoke(app, ["plan", "import", task_id, "--file", str(path)]).output
    ).group(0)

    lenient = cli.invoke(app, ["plan", "validate", task_id, "--plan", plan_id])
    strict = cli.invoke(app, ["plan", "validate", task_id, "--plan", plan_id, "--strict"])

    assert lenient.exit_code == 0, lenient.output
    assert strict.exit_code == 1
    assert "PATH_OVERLAP_UNCERTAIN" in strict.output


# --------------------------------------------------------------------------- #
# plan revise / regenerate
# --------------------------------------------------------------------------- #


def test_plan_revise_adds_a_revision(workspace, plan_fixture, storage) -> None:
    task_id = create_task()
    plan_id = generate_plan(task_id)

    result = cli.invoke(
        app,
        [
            "plan",
            "revise",
            task_id,
            "--plan",
            plan_id,
            "--file",
            str(plan_fixture("valid-hybrid.yaml", task_id)),
            "--reason",
            "Dividir API y cliente",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "revision 2" in result.output
    revisions = storage.task(task_id).plan_revisions_dir(plan_id)
    artefacts = sorted(item.name for item in revisions.iterdir() if "context" not in item.name)
    assert artefacts == ["0001.yaml", "0002.yaml"]


def test_plan_regenerate_keeps_the_same_plan(workspace) -> None:
    task_id = create_task()
    plan_id = generate_plan(task_id)

    result = cli.invoke(app, ["plan", "regenerate", task_id, "--plan", plan_id])

    assert result.exit_code == 0, result.output
    assert plan_id in result.output
    assert "revision 2" in result.output


# --------------------------------------------------------------------------- #
# plan approve / reject
# --------------------------------------------------------------------------- #


def test_plan_approve_shows_the_preview_then_creates_the_assignments(
    workspace, plan_fixture, storage
) -> None:
    task_id = create_task()
    path = plan_fixture("valid-hybrid.yaml", task_id)
    plan_id = PLAN_ID_PATTERN.search(
        cli.invoke(app, ["plan", "import", task_id, "--file", str(path)]).output
    ).group(0)

    result = cli.invoke(
        app, ["plan", "approve", task_id, "--plan", plan_id, "--revision", "1", "--yes"]
    )

    assert result.exit_code == 0, result.output
    assert "About to approve" in result.output
    assert "assignments  3" in result.output
    assert "3 created, all PENDING" in result.output
    assert "No branches or worktrees were created" in result.output

    state = state_of(storage, task_id)
    assert len(state["assignments"]) == 3
    assert {item["status"] for item in state["assignments"]} == {"PENDING"}
    assert state["plans"][0]["status"] == "APPROVED"


def test_plan_approve_needs_yes_when_there_is_nobody_to_ask(workspace, plan_fixture) -> None:
    task_id = create_task()
    path = plan_fixture("valid-hybrid.yaml", task_id)
    plan_id = PLAN_ID_PATTERN.search(
        cli.invoke(app, ["plan", "import", task_id, "--file", str(path)]).output
    ).group(0)

    result = cli.invoke(app, ["plan", "approve", task_id, "--plan", plan_id, "--revision", "1"])

    assert result.exit_code == 2
    assert "--yes" in result.output


def test_plan_approve_refuses_a_stale_revision(workspace, plan_fixture) -> None:
    task_id = create_task()
    plan_id = generate_plan(task_id)
    cli.invoke(
        app,
        [
            "plan",
            "revise",
            task_id,
            "--plan",
            plan_id,
            "--file",
            str(plan_fixture("valid-hybrid.yaml", task_id)),
            "--reason",
            "Mejor reparto",
        ],
    )

    result = cli.invoke(
        app, ["plan", "approve", task_id, "--plan", plan_id, "--revision", "1", "--yes"]
    )

    assert result.exit_code == 2
    assert "superseded by revision 2" in result.output


def test_plan_approve_refuses_a_plan_with_errors(workspace, plan_fixture) -> None:
    task_id = create_task()
    path = plan_fixture("invalid-cycle.yaml", task_id)
    plan_id = PLAN_ID_PATTERN.search(
        cli.invoke(app, ["plan", "import", task_id, "--file", str(path)]).output
    ).group(0)

    result = cli.invoke(
        app, ["plan", "approve", task_id, "--plan", plan_id, "--revision", "1", "--yes"]
    )

    assert result.exit_code == 2
    assert "never overridable" in result.output


def test_plan_approve_needs_accept_warnings(workspace, plan_fixture) -> None:
    task_id = create_task()
    path = plan_fixture("warning-uncertain-overlap.yaml", task_id)
    plan_id = PLAN_ID_PATTERN.search(
        cli.invoke(app, ["plan", "import", task_id, "--file", str(path)]).output
    ).group(0)

    refused = cli.invoke(
        app, ["plan", "approve", task_id, "--plan", plan_id, "--revision", "1", "--yes"]
    )
    accepted = cli.invoke(
        app,
        [
            "plan",
            "approve",
            task_id,
            "--plan",
            plan_id,
            "--revision",
            "1",
            "--yes",
            "--accept-warnings",
        ],
    )

    assert refused.exit_code == 2
    assert "--accept-warnings" in refused.output
    assert accepted.exit_code == 0, accepted.output
    assert "warnings" in accepted.output


def test_plan_reject_keeps_the_revisions(workspace, storage) -> None:
    task_id = create_task()
    plan_id = generate_plan(task_id)

    result = cli.invoke(
        app, ["plan", "reject", task_id, "--plan", plan_id, "--reason", "Prefiero por capas"]
    )

    assert result.exit_code == 0, result.output
    assert "Rejected" in result.output
    assert "Prefiero por capas" in result.output
    assert storage.task(task_id).plan_revision_file(plan_id, 1).is_file()
    assert state_of(storage, task_id)["assignments"] == []


# --------------------------------------------------------------------------- #
# task assignments / complete-assignment
# --------------------------------------------------------------------------- #


def approve_hybrid(task_id: str, plan_fixture) -> str:
    path = plan_fixture("valid-hybrid.yaml", task_id)
    plan_id = PLAN_ID_PATTERN.search(
        cli.invoke(app, ["plan", "import", task_id, "--file", str(path)]).output
    ).group(0)
    result = cli.invoke(
        app, ["plan", "approve", task_id, "--plan", plan_id, "--revision", "1", "--yes"]
    )
    assert result.exit_code == 0, result.output
    return plan_id


def assignments_of(task_id: str) -> dict[str, str]:
    """Map planned key -> assignment id, read from ``task assignments``."""
    result = cli.invoke(app, ["task", "assignments", task_id])
    assert result.exit_code == 0, result.output
    mapping: dict[str, str] = {}
    for line in result.output.splitlines():
        match = ASSIGNMENT_ID_PATTERN.search(line)
        if match is None:
            continue
        parts = line.split()
        if len(parts) > 1:
            mapping[parts[1]] = match.group(0)
    return mapping


def test_task_assignments_shows_the_derived_readiness(workspace, plan_fixture) -> None:
    task_id = create_task()
    approve_hybrid(task_id, plan_fixture)

    result = cli.invoke(app, ["task", "assignments", task_id])

    assert result.exit_code == 0, result.output
    assert "NOT_PREPARED" in result.output
    assert "WAITING_FOR_DEPENDENCIES" in result.output
    assert "waits for" in result.output


def test_a_dependent_assignment_cannot_be_started_early(workspace, plan_fixture) -> None:
    task_id = create_task()
    approve_hybrid(task_id, plan_fixture)
    docs = assignments_of(task_id)["docs"]

    prepared = cli.invoke(app, ["workspace", "prepare", task_id, "--assignment", docs])
    started = cli.invoke(app, ["task", "start", task_id, "--assignment", docs])

    assert prepared.exit_code == 0, prepared.output
    assert started.exit_code == 2
    assert "waiting for" in started.output.lower()


def test_completing_an_assignment_unblocks_the_next_level(workspace, plan_fixture) -> None:
    task_id = create_task()
    approve_hybrid(task_id, plan_fixture)
    identifiers = assignments_of(task_id)

    for key in ("api", "web"):
        assignment = identifiers[key]
        prepared = cli.invoke(app, ["workspace", "prepare", task_id, "--assignment", assignment])
        started = cli.invoke(app, ["task", "start", task_id, "--assignment", assignment])
        assert prepared.exit_code == 0, prepared.output
        assert started.exit_code == 0, started.output

    first = cli.invoke(
        app,
        [
            "task",
            "complete-assignment",
            task_id,
            "--assignment",
            identifiers["api"],
            "--summary",
            "Endpoint listo",
        ],
    )
    second = cli.invoke(
        app,
        [
            "task",
            "complete-assignment",
            task_id,
            "--assignment",
            identifiers["web"],
            "--summary",
            "Pantalla lista",
            "--checkpoint",
        ],
    )

    assert first.exit_code == 0, first.output
    assert "nothing was waiting" in first.output
    assert second.exit_code == 0, second.output
    assert identifiers["docs"] in second.output
    assert "checkpoint" in second.output


def test_completing_is_refused_for_an_assignment_that_never_started(
    workspace, plan_fixture
) -> None:
    task_id = create_task()
    approve_hybrid(task_id, plan_fixture)
    api = assignments_of(task_id)["api"]

    result = cli.invoke(
        app,
        ["task", "complete-assignment", task_id, "--assignment", api, "--summary", "Nada"],
    )

    assert result.exit_code == 2
    assert "PENDING" in result.output


# --------------------------------------------------------------------------- #
# Help
# --------------------------------------------------------------------------- #


def test_plan_help_lists_every_command() -> None:
    result = cli.invoke(app, ["plan", "--help"])

    assert result.exit_code == 0
    for command in (
        "generate",
        "import",
        "list",
        "show",
        "validate",
        "revise",
        "regenerate",
        "approve",
        "reject",
        "graph",
    ):
        assert command in result.output
