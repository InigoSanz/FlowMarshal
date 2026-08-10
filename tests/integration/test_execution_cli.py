"""The phase 5 command surface, through the real composition root.

Every agent is pointed at an executable that cannot exist, so these tests
exercise the CLI end to end without any possibility of reaching a real provider
- including on a machine where ``claude`` and ``codex`` are installed.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from flowmarshal.cli.app import app
from flowmarshal.storage.layout import StorageLayout

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

cli = CliRunner()

TASK_ID_PATTERN = re.compile(r"FM-\d{8}-[0-9A-Z]{8}")
ASSIGNMENT_ID_PATTERN = re.compile(r"ASG-[0-9A-Z]{8}")


@pytest.fixture
def workspace(
    git_repository: Path, verification_suite_file, unreachable_real_agents, monkeypatch
) -> Path:
    verification_suite_file(git_repository, "tests")
    unreachable_real_agents(git_repository)
    monkeypatch.chdir(git_repository)
    return git_repository


@pytest.fixture
def storage(isolated_storage_root: Path) -> StorageLayout:
    return StorageLayout(root=isolated_storage_root)


def create_task() -> str:
    result = cli.invoke(app, ["task", "create", "Exponer pedidos", "--acceptance", "AC one"])
    assert result.exit_code == 0, result.output
    match = TASK_ID_PATTERN.search(result.output)
    assert match is not None
    return match.group(0)


def assign(task_id: str, agent: str) -> str:
    result = cli.invoke(app, ["task", "assign", task_id, "--agent", agent])
    assert result.exit_code == 0, result.output
    match = ASSIGNMENT_ID_PATTERN.search(result.output)
    assert match is not None
    return match.group(0)


# --------------------------------------------------------------------------- #
# agent probe
# --------------------------------------------------------------------------- #


def test_agent_probe_renders_the_capability_matrix(workspace) -> None:
    result = cli.invoke(app, ["agent", "probe"])

    assert result.exit_code == 0, result.output
    assert "Headless safety" in result.output
    assert "UNAVAILABLE" in result.output  # nothing is installed under these names
    assert "does not pass flags that disable" in result.output


def test_agent_probe_can_quote_its_evidence(workspace) -> None:
    result = cli.invoke(app, ["agent", "probe", "claude", "--capabilities", "--evidence"])

    assert result.exit_code == 0, result.output
    assert "Evidence" in result.output


def test_agent_probe_of_one_agent_still_works_the_old_way(workspace) -> None:
    result = cli.invoke(app, ["agent", "probe", "fake"])

    assert result.exit_code == 0, result.output


# --------------------------------------------------------------------------- #
# run
# --------------------------------------------------------------------------- #


def test_run_dry_run_starts_nothing(workspace, storage) -> None:
    task_id = create_task()
    assign(task_id, "claude")

    result = cli.invoke(app, ["run", task_id, "--dry-run"])

    assert result.exit_code == 0, result.output
    assert "Dry run" in result.output
    assert "nothing was started" in result.output
    # The agent is not installed, so the dry run says why it could not run.
    assert "UNAVAILABLE" in result.output or "not installed" in result.output


def test_run_refuses_an_uninstalled_agent_without_launching_anything(workspace) -> None:
    task_id = create_task()
    assign(task_id, "claude")

    result = cli.invoke(app, ["run", task_id])

    assert result.exit_code == 1
    assert "skipped" in result.output


def test_run_reports_when_there_is_nothing_to_do(workspace) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["run", task_id])

    assert result.exit_code == 0, result.output
    assert "No agent was started" in result.output


def test_run_rejects_a_malformed_model_override(workspace) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["run", task_id, "--model", "claude"])

    assert result.exit_code == 2
    assert "agent=model" in result.output


def test_run_rejects_an_absurd_parallelism(workspace) -> None:
    task_id = create_task()

    zero = cli.invoke(app, ["run", task_id, "--max-parallel", "0"])
    huge = cli.invoke(app, ["run", task_id, "--max-parallel", "999"])

    assert zero.exit_code == 2
    assert huge.exit_code == 2


# --------------------------------------------------------------------------- #
# execution
# --------------------------------------------------------------------------- #


def test_execution_list_is_empty_before_anything_runs(workspace) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["execution", "list", task_id])

    assert result.exit_code == 0, result.output
    assert "No executions yet" in result.output


def test_execution_show_reports_an_unknown_execution(workspace) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["execution", "show", task_id, "--execution", "EXEC-00000001"])

    assert result.exit_code == 2
    assert "does not belong" in result.output


def test_execution_reconcile_check_is_clean_on_a_quiet_task(workspace) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["execution", "reconcile", task_id, "--check"])

    assert result.exit_code == 0, result.output
    assert "matches a live process" in result.output


def test_execution_reconcile_rejects_check_with_repair(workspace) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["execution", "reconcile", task_id, "--check", "--repair"])

    assert result.exit_code == 2
    assert "mutually exclusive" in result.output


# --------------------------------------------------------------------------- #
# task accept / continue
# --------------------------------------------------------------------------- #


def test_accepting_without_an_execution_is_refused(workspace) -> None:
    task_id = create_task()
    assignment_id = assign(task_id, "claude")

    result = cli.invoke(
        app, ["task", "accept-assignment", task_id, "--assignment", assignment_id, "--yes"]
    )

    assert result.exit_code == 2
    assert "no agent execution" in result.output


def test_continuing_an_assignment_that_never_ran_is_refused(workspace) -> None:
    task_id = create_task()
    assignment_id = assign(task_id, "claude")

    result = cli.invoke(
        app,
        [
            "task",
            "continue-assignment",
            task_id,
            "--assignment",
            assignment_id,
            "--message",
            "try again",
        ],
    )

    # The agent is not installed, so the turn is refused before anything runs.
    assert result.exit_code == 2
    assert "headlessly" in result.output or "not installed" in result.output


# --------------------------------------------------------------------------- #
# logs
# --------------------------------------------------------------------------- #


def test_logs_can_ask_for_an_execution_stream(workspace) -> None:
    task_id = create_task()
    assignment_id = assign(task_id, "claude")

    result = cli.invoke(app, ["logs", task_id, "--assignment", assignment_id])

    assert result.exit_code == 0, result.output
    assert "No execution has been recorded" in result.output


def test_logs_rejects_an_unknown_stream(workspace) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["logs", task_id, "--execution", "EXEC-00000001", "--stream", "wat"])

    assert result.exit_code == 2
    assert "stdout, stderr or events" in result.output


def test_logs_still_reads_the_task_history_by_default(workspace) -> None:
    task_id = create_task()

    result = cli.invoke(app, ["logs", task_id])

    assert result.exit_code == 0, result.output
    assert "TASK_CREATED" in result.output


# --------------------------------------------------------------------------- #
# The lease
# --------------------------------------------------------------------------- #


def test_a_mutating_command_is_refused_while_another_process_holds_the_lease(
    workspace, storage, lease_manager
) -> None:
    """Readers keep working; a second writer is told who has the task."""
    task_id = create_task()
    assign(task_id, "claude")

    from flowmarshal.storage.lease import FileTaskLeaseManager

    manager = FileTaskLeaseManager(storage, lease_manager._clock)
    with manager.acquire(task_id, command="flowmarshal run (another terminal)"):
        blocked = cli.invoke(app, ["run", task_id])
        readable = cli.invoke(app, ["status", task_id])
        listable = cli.invoke(app, ["execution", "list", task_id])

    assert blocked.exit_code == 2
    assert "currently controlled by" in blocked.output
    assert "Read-only commands" in blocked.output
    assert readable.exit_code == 0, readable.output
    assert listable.exit_code == 0, listable.output


def test_a_dry_run_does_not_take_the_lease(workspace, storage, lease_manager) -> None:
    """It mutates nothing, so it must not lock out the process doing the work."""
    task_id = create_task()
    assign(task_id, "claude")

    from flowmarshal.storage.lease import FileTaskLeaseManager

    manager = FileTaskLeaseManager(storage, lease_manager._clock)
    with manager.acquire(task_id, command="flowmarshal run (another terminal)"):
        result = cli.invoke(app, ["run", task_id, "--dry-run"])

    assert result.exit_code == 0, result.output
    assert "Dry run" in result.output


# --------------------------------------------------------------------------- #
# Help
# --------------------------------------------------------------------------- #


def test_the_new_commands_are_discoverable() -> None:
    root = cli.invoke(app, ["--help"])
    execution = cli.invoke(app, ["execution", "--help"])
    task = cli.invoke(app, ["task", "--help"])

    assert "run" in root.output
    assert "execution" in root.output
    for command in ("list", "show", "reconcile"):
        assert command in execution.output
    for command in ("accept-assignment", "continue-assignment"):
        assert command in task.output
