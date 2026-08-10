"""End-to-end CLI tests for the task lifecycle.

Driven through ``CliRunner`` against a real temporary Git repository, with the
storage root redirected by the autouse fixtures. Only the built-in fake agent is
ever executed.
"""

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
ASSIGNMENT_ID_PATTERN = re.compile(r"ASG-[0-9A-Z]{8}")
CHECKPOINT_ID_PATTERN = re.compile(r"CP-[0-9A-Z]{8}")


@pytest.fixture
def workspace(git_repository: Path, monkeypatch) -> Path:
    """The repository is the process cwd for the whole test."""
    monkeypatch.chdir(git_repository)
    return git_repository


@pytest.fixture
def storage(isolated_storage_root: Path) -> StorageLayout:
    """Where the CLI writes its tasks during these tests."""
    return StorageLayout(root=isolated_storage_root)


def create_task(*extra: str) -> str:
    """Run ``task create`` and return the generated id."""
    result = cli.invoke(app, ["task", "create", "Implementar gestion de devoluciones", *extra])
    assert result.exit_code == 0, result.output
    match = TASK_ID_PATTERN.search(result.output)
    assert match is not None, result.output
    return match.group(0)


def start_assignment(task_id: str) -> str:
    """Run ``task start`` and return the assignment id."""
    result = cli.invoke(app, ["task", "start", task_id, "--agent", "fake"])
    assert result.exit_code == 0, result.output
    match = ASSIGNMENT_ID_PATTERN.search(result.output)
    assert match is not None, result.output
    return match.group(0)


def worktree_of(storage: StorageLayout, task_id: str) -> Path:
    """Where the task's single workspace actually lives.

    From phase 3 the agent works in an isolated worktree, so a test that wants
    the agent to see a change has to make it there, not in the checkout.
    """
    documents = sorted(storage.task(task_id).workspaces_dir.glob("*.yaml"))
    assert documents, "no workspace document was written"
    payload = yaml.safe_load(documents[0].read_text(encoding="utf-8"))
    return Path(payload["worktree_path"])


# --------------------------------------------------------------------------- #
# task create
# --------------------------------------------------------------------------- #


def test_task_create(workspace, storage) -> None:
    result = cli.invoke(
        app,
        [
            "task",
            "create",
            "Implementar gestion de devoluciones",
            "--description",
            "Backend y validaciones",
            "--acceptance",
            "La operacion se persiste",
            "--acceptance",
            "Existen pruebas",
            "--constraint",
            "No realizar push",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "Created" in result.output
    task_id = TASK_ID_PATTERN.search(result.output)
    assert task_id is not None

    paths = storage.task(task_id.group(0))
    assert paths.task_file.is_file()
    assert paths.events_file.is_file()
    assert paths.state_file.is_file()

    contract = yaml.safe_load(paths.task_file.read_text(encoding="utf-8"))
    assert contract["title"] == "Implementar gestion de devoluciones"
    assert contract["acceptance_criteria"] == ["La operacion se persiste", "Existen pruebas"]
    assert contract["constraints"] == ["No realizar push"]
    assert str(workspace) in contract["repository"]["root"]


def test_task_create_outside_a_repository(path_with_spaces, monkeypatch) -> None:
    outside = path_with_spaces / "sin repositorio"
    outside.mkdir()
    monkeypatch.chdir(outside)

    result = cli.invoke(app, ["task", "create", "Nada"])

    assert result.exit_code == 2
    assert "not inside a Git repository" in result.output


def test_task_create_accepts_a_base_branch_override(workspace, storage) -> None:
    result = cli.invoke(app, ["task", "create", "Con rama", "--base-branch", "develop"])

    assert result.exit_code == 0
    task_id = TASK_ID_PATTERN.search(result.output)
    assert task_id is not None
    contract = yaml.safe_load(storage.task(task_id.group(0)).task_file.read_text(encoding="utf-8"))
    assert contract["repository"]["base_branch"] == "develop"


# --------------------------------------------------------------------------- #
# task list / show / status
# --------------------------------------------------------------------------- #


def test_task_list_without_tasks(workspace) -> None:
    result = cli.invoke(app, ["task", "list"])

    assert result.exit_code == 0
    assert "No tasks yet" in result.output


def test_task_list(workspace) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["task", "list"])

    assert result.exit_code == 0
    assert task_id in result.output
    assert "CREATED" in result.output
    assert "Implementar gestion de devoluciones" in result.output


def test_task_list_shows_a_corrupt_task_as_an_error(workspace, storage) -> None:
    task_id = create_task()
    with storage.task(task_id).events_file.open("a", encoding="utf-8") as handle:
        handle.write("definitely not json\n")

    result = cli.invoke(app, ["task", "list"])

    assert result.exit_code == 0, "one broken task must not abort the listing"
    assert task_id in result.output
    assert "ERROR" in result.output
    assert "line 2" in result.output


def test_task_show(workspace) -> None:
    task_id = create_task("--acceptance", "Existen pruebas")

    result = cli.invoke(app, ["task", "show", task_id])

    assert result.exit_code == 0
    assert task_id in result.output
    assert "Existen pruebas" in result.output
    assert "Assignments" in result.output
    assert "none yet" in result.output
    assert "TASK_CREATED" in result.output


def test_task_show_unknown_task(workspace) -> None:
    result = cli.invoke(app, ["task", "show", "FM-20260806-ZZZZZZZZ"])

    assert result.exit_code == 2
    assert "does not exist" in result.output
    assert "flowmarshal task list" in result.output


def test_task_show_rejects_a_malformed_id(workspace) -> None:
    result = cli.invoke(app, ["task", "show", "../../escape"])

    assert result.exit_code != 0
    assert "not a valid task id" in result.output


def test_status(workspace) -> None:
    task_id = create_task()
    assignment_id = start_assignment(task_id)

    result = cli.invoke(app, ["status", task_id])

    assert result.exit_code == 0
    assert "ACTIVE" in result.output
    assert assignment_id in result.output
    assert "RUNNING" in result.output
    assert "Checkpoints" in result.output
    assert "Last event" in result.output


# --------------------------------------------------------------------------- #
# task start
# --------------------------------------------------------------------------- #


def test_task_start(workspace) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["task", "start", task_id, "--agent", "fake"])

    assert result.exit_code == 0, result.output
    assert "Started" in result.output
    assert ASSIGNMENT_ID_PATTERN.search(result.output)
    assert "EXEC-" in result.output
    assert "RUNNING" in result.output
    assert "ACTIVE" in result.output


def test_task_start_is_the_in_process_path_and_refuses_a_real_agent(workspace) -> None:
    """``task start`` drives an agent *in process*; real CLIs go through ``run``.

    Kept deliberately: the phase 2 command still means what it meant, and the
    error points at the command that does drive external processes.
    """
    task_id = create_task()

    result = cli.invoke(app, ["task", "start", task_id, "--agent", "claude"])

    assert result.exit_code == 2
    assert "cannot be driven" in result.output or "external processes" in result.output


def test_task_start_with_an_unknown_agent(workspace) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["task", "start", task_id, "--agent", "gemini"])

    assert result.exit_code == 2
    assert "Unknown agent 'gemini'" in result.output


# --------------------------------------------------------------------------- #
# logs
# --------------------------------------------------------------------------- #


def test_logs(workspace) -> None:
    task_id = create_task()
    start_assignment(task_id)

    result = cli.invoke(app, ["logs", task_id])

    assert result.exit_code == 0
    assert "TASK_CREATED" in result.output
    assert "TASK_STATUS_CHANGED" in result.output
    assert "ASSIGNMENT_STARTED" in result.output
    assert "USER:local-user" in result.output


def test_logs_filters(workspace) -> None:
    task_id = create_task()
    start_assignment(task_id)

    by_type = cli.invoke(app, ["logs", task_id, "--event-type", "ASSIGNMENT_STARTED"])
    assert by_type.exit_code == 0
    assert "ASSIGNMENT_STARTED" in by_type.output
    assert "TASK_CREATED" not in by_type.output

    limited = cli.invoke(app, ["logs", task_id, "--limit", "1"])
    assert limited.exit_code == 0
    assert "ASSIGNMENT_STARTED" in limited.output
    assert "TASK_CREATED" not in limited.output

    by_agent = cli.invoke(app, ["logs", task_id, "--agent", "codex"])
    assert by_agent.exit_code == 0
    assert "no events match" in by_agent.output


def test_logs_has_no_follow_option(workspace) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["logs", task_id, "--follow"])

    assert result.exit_code != 0


# --------------------------------------------------------------------------- #
# checkpoint create
# --------------------------------------------------------------------------- #


def test_checkpoint_create(workspace, storage) -> None:
    task_id = create_task()
    assignment_id = start_assignment(task_id)
    worktree = worktree_of(storage, task_id)
    (worktree / "informe de ventas.txt").write_text("cañón\n", encoding="utf-8")

    result = cli.invoke(app, ["checkpoint", "create", task_id, "--assignment", assignment_id])

    assert result.exit_code == 0, result.output
    assert "Checkpoint" in result.output
    match = CHECKPOINT_ID_PATTERN.search(result.output)
    assert match is not None
    checkpoint_id = match.group(0)

    directory = storage.task(task_id).checkpoint_dir(checkpoint_id)
    assert (directory / "checkpoint.yaml").is_file()

    manifest = yaml.safe_load((directory / "checkpoint.yaml").read_text(encoding="utf-8"))
    assert manifest["assignment_id"] == assignment_id
    assert manifest["agent_id"] == "fake"
    assert "informe de ventas.txt" in str(manifest["git"]["changes"])
    assert "untracked" in result.output.lower()


def test_checkpoint_create_with_an_unknown_assignment(workspace) -> None:
    task_id = create_task()
    start_assignment(task_id)

    result = cli.invoke(app, ["checkpoint", "create", task_id, "--assignment", "ASG-ZZZZZZZZ"])

    assert result.exit_code == 2
    assert "does not belong to task" in result.output


# --------------------------------------------------------------------------- #
# handoff
# --------------------------------------------------------------------------- #


def test_handoff(workspace, storage) -> None:
    task_id = create_task()
    assignment_id = start_assignment(task_id)

    result = cli.invoke(
        app,
        [
            "handoff",
            task_id,
            "--from-assignment",
            assignment_id,
            "--to-agent",
            "fake",
            "--reason",
            "Transferencia manual",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "Handed off" in result.output
    assert "HANDED_OFF" in result.output
    assert "READY" in result.output
    assert "COMPLETED" not in result.output
    assert "Transferencia manual" in result.output

    ids = ASSIGNMENT_ID_PATTERN.findall(result.output)
    assert assignment_id in ids
    assert len({*ids}) == 2, "a handoff must create a distinct assignment"


def test_handoff_updates_the_projection(workspace) -> None:
    task_id = create_task()
    assignment_id = start_assignment(task_id)
    cli.invoke(app, ["handoff", task_id, "--from-assignment", assignment_id, "--to-agent", "fake"])

    result = cli.invoke(app, ["status", task_id])

    assert result.exit_code == 0
    assert "HANDED_OFF" in result.output
    assert "READY" in result.output
    assert "HANDOFF_COMPLETED" in result.output


def test_handoff_to_a_real_agent_is_allowed_from_phase_5(workspace) -> None:
    """Handing work to a real agent is the whole point of the quota case.

    Nothing is launched here: a handoff moves an assignment, it does not start
    one.
    """
    task_id = create_task()
    assignment_id = start_assignment(task_id)

    result = cli.invoke(
        app, ["handoff", task_id, "--from-assignment", assignment_id, "--to-agent", "codex"]
    )

    assert result.exit_code == 0, result.output
    assert "codex" in result.output


def test_handoff_to_an_unknown_agent_is_refused(workspace) -> None:
    task_id = create_task()
    assignment_id = start_assignment(task_id)

    result = cli.invoke(
        app, ["handoff", task_id, "--from-assignment", assignment_id, "--to-agent", "gemini"]
    )

    assert result.exit_code == 2


def test_handoff_from_a_terminal_assignment(workspace) -> None:
    task_id = create_task()
    assignment_id = start_assignment(task_id)
    cli.invoke(app, ["handoff", task_id, "--from-assignment", assignment_id, "--to-agent", "fake"])

    result = cli.invoke(
        app, ["handoff", task_id, "--from-assignment", assignment_id, "--to-agent", "fake"]
    )

    assert result.exit_code == 2
    assert "cannot be handed off" in result.output


# --------------------------------------------------------------------------- #
# rebuild-state
# --------------------------------------------------------------------------- #


def test_rebuild_state_check_passes_on_a_fresh_task(workspace) -> None:
    task_id = create_task()
    start_assignment(task_id)

    result = cli.invoke(app, ["task", "rebuild-state", task_id, "--check"])

    assert result.exit_code == 0
    assert "matches the event log" in result.output
    assert "nothing was written" in result.output


def test_rebuild_state_check_fails_on_drift(workspace, storage) -> None:
    task_id = create_task()
    start_assignment(task_id)

    state_file = storage.task(task_id).state_file
    payload = yaml.safe_load(state_file.read_text(encoding="utf-8"))
    payload["status"] = "CREATED"
    state_file.write_text(yaml.safe_dump(payload), encoding="utf-8")
    before = state_file.read_bytes()

    result = cli.invoke(app, ["task", "rebuild-state", task_id, "--check"])

    assert result.exit_code == 1
    assert "disagrees with the event log" in result.output
    assert state_file.read_bytes() == before, "--check must not write"


def test_rebuild_state_repairs_the_cache(workspace, storage) -> None:
    task_id = create_task()
    start_assignment(task_id)
    state_file = storage.task(task_id).state_file
    state_file.unlink()

    result = cli.invoke(app, ["task", "rebuild-state", task_id])

    assert result.exit_code == 0
    assert "was missing" in result.output
    assert "rebuilt" in result.output
    assert state_file.is_file()

    recheck = cli.invoke(app, ["task", "rebuild-state", task_id, "--check"])
    assert recheck.exit_code == 0


# --------------------------------------------------------------------------- #
# The whole flow
# --------------------------------------------------------------------------- #


def test_the_complete_phase_two_flow(workspace, storage) -> None:
    """create -> start -> checkpoint -> handoff -> status -> logs -> rebuild."""
    task_id = create_task("--acceptance", "Existen pruebas", "--constraint", "No realizar push")
    assignment_id = start_assignment(task_id)
    (worktree_of(storage, task_id) / "README.md").write_text("# cambiado\n", encoding="utf-8")

    checkpoint = cli.invoke(app, ["checkpoint", "create", task_id, "--assignment", assignment_id])
    assert checkpoint.exit_code == 0, checkpoint.output

    relay = cli.invoke(
        app,
        [
            "handoff",
            task_id,
            "--from-assignment",
            assignment_id,
            "--to-agent",
            "fake",
            "--reason",
            "Limite de uso",
        ],
    )
    assert relay.exit_code == 0, relay.output

    assert cli.invoke(app, ["status", task_id]).exit_code == 0
    assert cli.invoke(app, ["logs", task_id]).exit_code == 0
    assert cli.invoke(app, ["task", "rebuild-state", task_id, "--check"]).exit_code == 0

    paths = storage.task(task_id)
    events = paths.events_file.read_text(encoding="utf-8").splitlines()
    # created, assigned, workspace, activated, started, checkpoint, checkpoint, handoff
    assert len(events) == 8

    state = yaml.safe_load(paths.state_file.read_text(encoding="utf-8"))
    assert state["status"] == "ACTIVE"
    assert len(state["assignments"]) == 2
    assert {item["status"] for item in state["assignments"]} == {"HANDED_OFF", "READY"}
    assert len(state["checkpoints"]) == 2

    # The relay reused the workspace instead of creating a second one.
    assert len(state["workspaces"]) == 1
    assert {item["workspace_id"] for item in state["assignments"]} == {state["workspaces"][0]["id"]}
