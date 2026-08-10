"""End-to-end CLI tests for assignments and workspaces."""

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
WORKSPACE_ID_PATTERN = re.compile(r"WS-[0-9A-Z]{8}")


@pytest.fixture
def workspace(git_repository: Path, monkeypatch) -> Path:
    """The repository is the process cwd for the whole test."""
    monkeypatch.chdir(git_repository)
    return git_repository


@pytest.fixture
def storage(isolated_storage_root: Path) -> StorageLayout:
    return StorageLayout(root=isolated_storage_root)


def create_task(title: str = "Gestion de devoluciones") -> str:
    result = cli.invoke(app, ["task", "create", title])
    assert result.exit_code == 0, result.output
    match = TASK_ID_PATTERN.search(result.output)
    assert match is not None
    return match.group(0)


def assign(task_id: str, agent: str = "fake") -> str:
    result = cli.invoke(app, ["task", "assign", task_id, "--agent", agent])
    assert result.exit_code == 0, result.output
    match = ASSIGNMENT_ID_PATTERN.search(result.output)
    assert match is not None
    return match.group(0)


def prepare(task_id: str, assignment_id: str) -> str:
    result = cli.invoke(app, ["workspace", "prepare", task_id, "--assignment", assignment_id])
    assert result.exit_code == 0, result.output
    match = WORKSPACE_ID_PATTERN.search(result.output)
    assert match is not None
    return match.group(0)


def workspace_document(storage: StorageLayout, task_id: str, workspace_id: str) -> dict[str, str]:
    path = storage.task(task_id).workspace_file(workspace_id)
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(payload)


# --------------------------------------------------------------------------- #
# task assign
# --------------------------------------------------------------------------- #


def test_task_assign_creates_a_pending_assignment(workspace, storage) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["task", "assign", task_id, "--agent", "fake"])

    assert result.exit_code == 0, result.output
    assert "Assigned" in result.output
    assert "PENDING" in result.output
    assert "workspace prepare" in result.output

    state = yaml.safe_load(storage.task(task_id).state_file.read_text(encoding="utf-8"))
    assert len(state["assignments"]) == 1
    assert state["assignments"][0]["status"] == "PENDING"
    assert state["assignments"][0]["workspace_id"] is None
    assert state["workspaces"] == []


def test_a_real_agent_can_be_assigned_work(workspace, storage) -> None:
    """Phase 5 drives real CLIs, so declaring work for one is legitimate.

    Whether *this machine's* installed build can be driven headlessly is a
    separate question, answered by a probe when the assignment runs - and it
    must not stop a plan being written on a machine that has not installed the
    agent yet.
    """
    task_id = create_task()

    result = cli.invoke(app, ["task", "assign", task_id, "--agent", "claude"])

    assert result.exit_code == 0, result.output
    state = yaml.safe_load(storage.task(task_id).state_file.read_text(encoding="utf-8"))
    assert state["assignments"][0]["agent_id"] == "claude"
    assert state["assignments"][0]["status"] == "PENDING"


def test_assigning_an_unknown_agent_is_still_refused(workspace) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["task", "assign", task_id, "--agent", "gemini"])

    assert result.exit_code == 2


# --------------------------------------------------------------------------- #
# workspace prepare
# --------------------------------------------------------------------------- #


def test_workspace_prepare(workspace, storage) -> None:
    task_id = create_task()
    assignment_id = assign(task_id)

    result = cli.invoke(app, ["workspace", "prepare", task_id, "--assignment", assignment_id])

    assert result.exit_code == 0, result.output
    assert "Prepared" in result.output
    assert "flowmarshal/" in result.output
    workspace_id = WORKSPACE_ID_PATTERN.search(result.output)
    assert workspace_id is not None

    document = workspace_document(storage, task_id, workspace_id.group(0))
    worktree = Path(document["worktree_path"])
    assert worktree.is_dir()
    assert (worktree / "README.md").is_file()
    assert document["branch_name"].startswith("flowmarshal/")

    state = yaml.safe_load(storage.task(task_id).state_file.read_text(encoding="utf-8"))
    assert state["assignments"][0]["status"] == "READY"


def test_preparing_twice_for_one_assignment_is_refused(workspace) -> None:
    task_id = create_task()
    assignment_id = assign(task_id)
    prepare(task_id, assignment_id)

    result = cli.invoke(app, ["workspace", "prepare", task_id, "--assignment", assignment_id])

    assert result.exit_code == 2
    assert "already uses workspace" in result.output


def test_two_assignments_get_two_isolated_workspaces(workspace, storage) -> None:
    task_id = create_task()
    backend = assign(task_id)
    frontend = assign(task_id)

    first = prepare(task_id, backend)
    second = prepare(task_id, frontend)

    a = workspace_document(storage, task_id, first)
    b = workspace_document(storage, task_id, second)

    assert a["branch_name"] != b["branch_name"]
    assert a["worktree_path"] != b["worktree_path"]
    assert Path(a["worktree_path"]).is_dir()
    assert Path(b["worktree_path"]).is_dir()

    # Changes in one are invisible in the other and in the checkout.
    (Path(a["worktree_path"]) / "backend.txt").write_text("api\n", encoding="utf-8")
    assert not (Path(b["worktree_path"]) / "backend.txt").exists()
    assert not (workspace / "backend.txt").exists()


# --------------------------------------------------------------------------- #
# task start
# --------------------------------------------------------------------------- #


def test_task_start_with_an_existing_assignment(workspace, storage) -> None:
    task_id = create_task()
    assignment_id = assign(task_id)
    workspace_id = prepare(task_id, assignment_id)

    result = cli.invoke(app, ["task", "start", task_id, "--assignment", assignment_id])

    assert result.exit_code == 0, result.output
    assert "Started" in result.output
    assert "RUNNING" in result.output
    assert workspace_id in result.output
    assert "working in" in result.output

    document = workspace_document(storage, task_id, workspace_id)
    assert str(Path(document["worktree_path"])) in result.output


def test_task_start_with_agent_does_all_three_steps(workspace, storage) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["task", "start", task_id, "--agent", "fake"])

    assert result.exit_code == 0, result.output
    assert WORKSPACE_ID_PATTERN.search(result.output)

    events = storage.task(task_id).events_file.read_text(encoding="utf-8").splitlines()
    types = [yaml.safe_load(line)["event_type"] for line in events]
    assert types == [
        "TASK_CREATED",
        "ASSIGNMENT_CREATED",
        "WORKSPACE_PREPARED",
        "TASK_STATUS_CHANGED",
        "ASSIGNMENT_STARTED",
    ]


def test_agent_and_assignment_cannot_be_combined(workspace) -> None:
    task_id = create_task()
    assignment_id = assign(task_id)

    result = cli.invoke(
        app,
        ["task", "start", task_id, "--agent", "fake", "--assignment", assignment_id],
    )

    assert result.exit_code == 2
    assert "cannot be combined" in result.output


def test_starting_without_a_workspace_is_refused(workspace) -> None:
    task_id = create_task()
    assignment_id = assign(task_id)

    result = cli.invoke(app, ["task", "start", task_id, "--assignment", assignment_id])

    assert result.exit_code == 2
    assert "has no workspace yet" in result.output
    assert "workspace prepare" in result.output


# --------------------------------------------------------------------------- #
# workspace list / show
# --------------------------------------------------------------------------- #


def test_workspace_list_without_workspaces(workspace) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["workspace", "list", task_id])

    assert result.exit_code == 0
    assert "No workspaces yet" in result.output


def test_workspace_list(workspace, storage) -> None:
    task_id = create_task()
    assignment_id = assign(task_id)
    workspace_id = prepare(task_id, assignment_id)
    document = workspace_document(storage, task_id, workspace_id)
    (Path(document["worktree_path"]) / "sucio.txt").write_text("x\n", encoding="utf-8")

    result = cli.invoke(app, ["workspace", "list", task_id])

    assert result.exit_code == 0
    assert workspace_id in result.output
    assert assignment_id in result.output
    assert "ASSIGNMENT" in result.output
    assert "READY" in result.output, "the recorded status"
    assert "DIRTY" in result.output, "what git actually shows"
    assert document["branch_name"] in result.output


def test_workspace_show(workspace, storage) -> None:
    task_id = create_task()
    assignment_id = assign(task_id)
    workspace_id = prepare(task_id, assignment_id)
    cli.invoke(app, ["task", "start", task_id, "--assignment", assignment_id])

    result = cli.invoke(app, ["workspace", "show", task_id, "--workspace", workspace_id])

    assert result.exit_code == 0, result.output
    assert workspace_id in result.output
    assert assignment_id in result.output
    assert "Base commit" in result.output
    assert "Assignments on this line of work" in result.output
    assert "(active)" in result.output


def test_workspace_show_unknown(workspace) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["workspace", "show", task_id, "--workspace", "WS-ZZZZZZZZ"])

    assert result.exit_code == 2
    assert "does not belong to task" in result.output


# --------------------------------------------------------------------------- #
# workspace remove
# --------------------------------------------------------------------------- #


def test_workspace_remove_keeps_the_branch(workspace, storage) -> None:
    task_id = create_task()
    workspace_id = prepare(task_id, assign(task_id))
    document = workspace_document(storage, task_id, workspace_id)
    worktree = Path(document["worktree_path"])

    result = cli.invoke(app, ["workspace", "remove", task_id, "--workspace", workspace_id])

    assert result.exit_code == 0, result.output
    assert "Removed" in result.output
    assert "branch kept" in result.output
    assert "History and checkpoints are kept" in result.output
    assert not worktree.exists()


def test_workspace_remove_refuses_a_dirty_worktree(workspace, storage) -> None:
    task_id = create_task()
    workspace_id = prepare(task_id, assign(task_id))
    worktree = Path(workspace_document(storage, task_id, workspace_id)["worktree_path"])
    (worktree / "README.md").write_text("# cambiado\n", encoding="utf-8")

    result = cli.invoke(app, ["workspace", "remove", task_id, "--workspace", workspace_id])

    assert result.exit_code == 2
    assert "would discard them" in result.output
    assert "--force" in result.output
    assert worktree.is_dir(), "nothing should have been removed"


def test_workspace_remove_with_force(workspace, storage) -> None:
    task_id = create_task()
    workspace_id = prepare(task_id, assign(task_id))
    worktree = Path(workspace_document(storage, task_id, workspace_id)["worktree_path"])
    (worktree / "README.md").write_text("# cambiado\n", encoding="utf-8")

    result = cli.invoke(
        app,
        [
            "workspace",
            "remove",
            task_id,
            "--workspace",
            workspace_id,
            "--force",
            "--reason",
            "ya no hace falta",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "discarded" in result.output
    assert not worktree.exists()


def test_workspace_remove_with_delete_branch(workspace, storage) -> None:
    task_id = create_task()
    workspace_id = prepare(task_id, assign(task_id))

    result = cli.invoke(
        app,
        ["workspace", "remove", task_id, "--workspace", workspace_id, "--delete-branch"],
    )

    assert result.exit_code == 0, result.output
    assert "deleted" in result.output


def test_workspace_remove_unknown(workspace) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["workspace", "remove", task_id, "--workspace", "WS-ZZZZZZZZ"])

    assert result.exit_code == 2
    assert "does not belong to task" in result.output


# --------------------------------------------------------------------------- #
# workspace reconcile
# --------------------------------------------------------------------------- #


def test_reconcile_check_on_a_healthy_task(workspace) -> None:
    task_id = create_task()
    prepare(task_id, assign(task_id))

    result = cli.invoke(app, ["workspace", "reconcile", task_id, "--check"])

    assert result.exit_code == 0, result.output
    assert "agree" in result.output


def test_reconcile_check_fails_on_divergence(workspace, storage) -> None:
    task_id = create_task()
    workspace_id = prepare(task_id, assign(task_id))
    document = storage.task(task_id).workspace_file(workspace_id)
    document.unlink()

    result = cli.invoke(app, ["workspace", "reconcile", task_id, "--check"])

    assert result.exit_code == 1
    assert "STALE_METADATA" in result.output
    assert "made no changes" in result.output
    assert not document.exists()


def test_reconcile_repair_rewrites_metadata(workspace, storage) -> None:
    task_id = create_task()
    workspace_id = prepare(task_id, assign(task_id))
    document = storage.task(task_id).workspace_file(workspace_id)
    document.unlink()

    result = cli.invoke(app, ["workspace", "reconcile", task_id, "--repair"])

    assert result.exit_code == 0, result.output
    assert "Repaired" in result.output
    assert document.is_file()


def test_reconcile_rejects_check_and_repair_together(workspace) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["workspace", "reconcile", task_id, "--check", "--repair"])

    assert result.exit_code == 2
    assert "mutually exclusive" in result.output


def test_reconcile_repair_never_deletes(workspace, storage) -> None:
    task_id = create_task()
    workspace_id = prepare(task_id, assign(task_id))
    worktree = Path(workspace_document(storage, task_id, workspace_id)["worktree_path"])
    shutil.rmtree(worktree)

    result = cli.invoke(app, ["workspace", "reconcile", task_id, "--repair"])

    assert result.exit_code == 0, result.output
    assert "MISSING" in result.output
    assert "nothing was deleted" in result.output


# --------------------------------------------------------------------------- #
# workspace prepare-integration
# --------------------------------------------------------------------------- #


def test_prepare_integration(workspace, storage) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["workspace", "prepare-integration", task_id])

    assert result.exit_code == 0, result.output
    assert "INTEGRATION" in result.output
    assert "/integration" in result.output
    assert "No branches are merged into it yet" in result.output

    workspace_id = WORKSPACE_ID_PATTERN.search(result.output)
    assert workspace_id is not None
    document = workspace_document(storage, task_id, workspace_id.group(0))
    assert Path(document["worktree_path"]).is_dir()
    assert document["kind"] == "INTEGRATION"


def test_only_one_integration_workspace(workspace) -> None:
    task_id = create_task()
    cli.invoke(app, ["workspace", "prepare-integration", task_id])

    result = cli.invoke(app, ["workspace", "prepare-integration", task_id])

    assert result.exit_code == 2
    assert "already has an integration workspace" in result.output


# --------------------------------------------------------------------------- #
# The whole phase 3 flow
# --------------------------------------------------------------------------- #


def test_the_complete_phase_three_flow(workspace, storage) -> None:
    """Two isolated lines of work, a relay that reuses one, and a safe removal."""
    task_id = create_task("Gestion de devoluciones")

    backend = assign(task_id)
    backend_workspace = prepare(task_id, backend)
    frontend = assign(task_id)
    frontend_workspace = prepare(task_id, frontend)

    assert cli.invoke(app, ["task", "start", task_id, "--assignment", backend]).exit_code == 0
    assert cli.invoke(app, ["task", "start", task_id, "--assignment", frontend]).exit_code == 0

    backend_path = Path(workspace_document(storage, task_id, backend_workspace)["worktree_path"])
    frontend_path = Path(workspace_document(storage, task_id, frontend_workspace)["worktree_path"])
    (backend_path / "servicio.py").write_text("# backend\n", encoding="utf-8")
    (frontend_path / "pantalla.ts").write_text("// frontend\n", encoding="utf-8")

    checkpoint = cli.invoke(app, ["checkpoint", "create", task_id, "--assignment", backend])
    assert checkpoint.exit_code == 0, checkpoint.output
    assert "servicio.py" not in frontend_path.as_posix()
    assert not (frontend_path / "servicio.py").exists()

    relay = cli.invoke(
        app,
        [
            "handoff",
            task_id,
            "--from-assignment",
            backend,
            "--to-agent",
            "fake",
            "--reason",
            "Limite de uso",
        ],
    )
    assert relay.exit_code == 0, relay.output

    state = yaml.safe_load(storage.task(task_id).state_file.read_text(encoding="utf-8"))
    workspaces = state["workspaces"]
    assert len(workspaces) == 2, "the relay must not have created a third workspace"

    line = next(item for item in workspaces if item["id"] == backend_workspace)
    assert len(line["assignment_ids"]) == 2
    assert line["active_assignment_id"] != backend
    # The uncommitted work is still waiting for the incoming session.
    assert (backend_path / "servicio.py").is_file()

    assert cli.invoke(app, ["workspace", "reconcile", task_id, "--check"]).exit_code == 0

    removal = cli.invoke(
        app,
        ["workspace", "remove", task_id, "--workspace", frontend_workspace, "--force"],
    )
    assert removal.exit_code == 0, removal.output
    assert not frontend_path.exists()
    assert backend_path.is_dir(), "removing one workspace must not touch the other"

    # The user's own checkout was never involved.
    assert not (workspace / "servicio.py").exists()
    assert not (workspace / "pantalla.ts").exists()
