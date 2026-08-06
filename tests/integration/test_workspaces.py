"""Isolated Git worktrees against real, temporary repositories.

Nothing here runs a real agent CLI, and nothing writes outside the temporary
storage root.
"""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from flowmarshal.agents.fake import FakeAgentAdapter
from flowmarshal.application.create_assignment import CreateAssignmentService
from flowmarshal.application.create_checkpoint import CreateCheckpointService
from flowmarshal.application.create_task import CreateTaskService, NewTaskRequest
from flowmarshal.application.handoff import HandoffService
from flowmarshal.application.prepare_workspace import PrepareWorkspaceService
from flowmarshal.application.reconcile_workspaces import DivergenceKind, ReconcileWorkspacesService
from flowmarshal.application.remove_workspace import (
    RemoveWorkspaceService,
    ensure_branch_is_deletable,
)
from flowmarshal.application.start_assignment import StartAssignmentService
from flowmarshal.application.workspace_queries import ListWorkspacesService, ShowWorkspaceService
from flowmarshal.domain.assignments import AssignmentStatus
from flowmarshal.domain.branch_policy import BranchNamePolicy
from flowmarshal.domain.events import EventType
from flowmarshal.domain.workspaces import WorkspaceKind, WorkspaceStatus
from flowmarshal.errors import (
    BranchProtectedError,
    GitCommandError,
    WorkspaceAlreadyExistsError,
    WorkspaceCompensationError,
    WorkspaceDirtyError,
    WorkspaceError,
    WorkspaceNotFoundError,
    WorkspacePathTooLongError,
)
from flowmarshal.git.cli_client import GitCliClient
from flowmarshal.storage.event_store import JsonlEventStore
from flowmarshal.storage.workspace_paths import WorkspacePathPolicy, same_path

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


@pytest.fixture
def services(services_factory, git_client):
    return services_factory(git_client)


@pytest.fixture
def two_agent_services(services_factory, git_client, fixed_clock):
    return services_factory(
        git_client,
        agents=[
            FakeAgentAdapter(clock=fixed_clock),
            FakeAgentAdapter(agent_id="codex", clock=fixed_clock),
        ],
    )


async def make_task(services, repository: Path, title: str = "Gestion de devoluciones"):
    return await CreateTaskService(services).execute(NewTaskRequest(title=title, cwd=repository))


async def assign(services, task_id: str, agent: str = "fake"):
    return await CreateAssignmentService(services).execute(task_id, agent)


async def prepare(services, task_id: str, assignment_id: str | None = None, **kwargs: object):
    return await PrepareWorkspaceService(services, paths=services.workspace_paths).execute(
        task_id, assignment_id=assignment_id, **kwargs
    )


# --------------------------------------------------------------------------- #
# Creating workspaces
# --------------------------------------------------------------------------- #


async def test_prepare_creates_a_branch_and_a_worktree(services, git_client, git_repository):
    created = await make_task(services, git_repository)
    assignment = await assign(services, created.spec.id)

    prepared = await prepare(services, created.spec.id, assignment.assignment_id)
    workspace = prepared.workspace

    assert workspace.kind is WorkspaceKind.ASSIGNMENT
    assert workspace.branch_name.startswith("flowmarshal/")
    assert workspace.worktree_path.is_dir()
    assert (workspace.worktree_path / "README.md").is_file()
    assert workspace.base_commit == created.spec.repository.base_commit

    # Git agrees, which is the only authority that counts.
    registered = await git_client.worktree_at(git_repository, workspace.worktree_path)
    assert registered is not None
    assert registered.branch == workspace.branch_name
    assert registered.head == workspace.base_commit

    assert prepared.assignment is not None
    assert prepared.assignment.status is AssignmentStatus.READY


async def test_prepare_records_an_event_and_a_metadata_document(services, git_repository):
    created = await make_task(services, git_repository)
    assignment = await assign(services, created.spec.id)
    prepared = await prepare(services, created.spec.id, assignment.assignment_id)

    events = await services.read_events(created.spec.id)
    assert events[-1].event_type is EventType.WORKSPACE_PREPARED
    assert events[-1].payload.verified

    stored = await services.workspaces.load(created.spec.id, prepared.workspace.id)
    assert stored == prepared.workspace


async def test_the_main_checkout_is_untouched(services, run_git, git_repository):
    created = await make_task(services, git_repository)
    assignment = await assign(services, created.spec.id)
    await prepare(services, created.spec.id, assignment.assignment_id)

    assert (await run_git(git_repository, "status", "--porcelain")).strip() == ""
    assert (await run_git(git_repository, "branch", "--show-current")).strip() == "main"


async def test_two_assignments_get_different_branches_and_paths(services, git_repository):
    created = await make_task(services, git_repository)
    backend = await assign(services, created.spec.id)
    frontend = await assign(services, created.spec.id)

    first = (await prepare(services, created.spec.id, backend.assignment_id)).workspace
    second = (await prepare(services, created.spec.id, frontend.assignment_id)).workspace

    assert first.id != second.id
    assert first.branch_name != second.branch_name
    assert not same_path(first.worktree_path, second.worktree_path)
    assert first.worktree_path.is_dir()
    assert second.worktree_path.is_dir()


async def test_changes_in_one_workspace_do_not_reach_the_other(services, git_repository):
    created = await make_task(services, git_repository)
    first = await prepare(
        services, created.spec.id, (await assign(services, created.spec.id)).assignment_id
    )
    second = await prepare(
        services, created.spec.id, (await assign(services, created.spec.id)).assignment_id
    )

    (first.workspace.worktree_path / "backend.txt").write_text("api\n", encoding="utf-8")

    assert not (second.workspace.worktree_path / "backend.txt").exists()
    assert not (created.spec.repository.root / "backend.txt").exists()


async def test_the_worktree_starts_from_the_recorded_base_commit(services, run_git, git_repository):
    """The task's commit, not wherever the base branch has moved to since."""
    created = await make_task(services, git_repository)
    original = created.spec.repository.base_commit
    assert original is not None

    (git_repository / "posterior.txt").write_text("later\n", encoding="utf-8")
    await run_git(git_repository, "add", "posterior.txt")
    await run_git(git_repository, "commit", "-m", "Moved main forward")
    moved = (await run_git(git_repository, "rev-parse", "HEAD")).strip()
    assert moved != original

    assignment = await assign(services, created.spec.id)
    prepared = await prepare(services, created.spec.id, assignment.assignment_id)

    head = (await run_git(prepared.workspace.worktree_path, "rev-parse", "HEAD")).strip()
    assert head == original
    assert not (prepared.workspace.worktree_path / "posterior.txt").exists()


async def test_a_unicode_repository_path_is_supported(services, run_git, path_with_spaces):
    repository = path_with_spaces / "cañón integración"
    repository.mkdir()
    await run_git(repository, "init", "--initial-branch=main")
    await run_git(repository, "config", "user.name", "FlowMarshal Test")
    await run_git(repository, "config", "user.email", "test@flowmarshal.invalid")
    (repository / "léeme.md").write_text("# cañón\n", encoding="utf-8")
    await run_git(repository, "add", "léeme.md")
    await run_git(repository, "commit", "-m", "Initial")

    created = await make_task(services, repository)
    assignment = await assign(services, created.spec.id)
    prepared = await prepare(services, created.spec.id, assignment.assignment_id)

    assert (prepared.workspace.worktree_path / "léeme.md").is_file()


async def test_a_non_default_base_branch_is_supported(services, run_git, git_repository):
    await run_git(git_repository, "checkout", "-b", "develop")
    (git_repository / "develop.txt").write_text("x\n", encoding="utf-8")
    await run_git(git_repository, "add", "develop.txt")
    await run_git(git_repository, "commit", "-m", "On develop")

    created = await make_task(services, git_repository)
    assert created.spec.repository.base_branch == "develop"

    prepared = await prepare(
        services, created.spec.id, (await assign(services, created.spec.id)).assignment_id
    )

    assert (prepared.workspace.worktree_path / "develop.txt").is_file()


async def test_the_same_task_id_in_two_repositories_does_not_collide(
    services_factory, git_client, run_git, git_repository, path_with_spaces
):
    services = services_factory(git_client)
    other = path_with_spaces / "otra api"
    other.mkdir()
    await run_git(other, "init", "--initial-branch=main")
    await run_git(other, "config", "user.name", "FlowMarshal Test")
    await run_git(other, "config", "user.email", "test@flowmarshal.invalid")
    (other / "README.md").write_text("# otra\n", encoding="utf-8")
    await run_git(other, "add", "README.md")
    await run_git(other, "commit", "-m", "Initial")

    first = await make_task(services, git_repository, title="Uno")
    second = await make_task(services, other, title="Dos")

    a = await prepare(
        services, first.spec.id, (await assign(services, first.spec.id)).assignment_id
    )
    b = await prepare(
        services, second.spec.id, (await assign(services, second.spec.id)).assignment_id
    )

    assert a.workspace.worktree_path.parent.parent != b.workspace.worktree_path.parent.parent


# --------------------------------------------------------------------------- #
# Refusals
# --------------------------------------------------------------------------- #


async def test_a_second_workspace_for_one_assignment_is_refused(services, git_repository):
    created = await make_task(services, git_repository)
    assignment = await assign(services, created.spec.id)
    await prepare(services, created.spec.id, assignment.assignment_id)

    with pytest.raises(WorkspaceAlreadyExistsError):
        await prepare(services, created.spec.id, assignment.assignment_id)


async def test_an_existing_branch_is_refused(services, run_git, git_repository):
    created = await make_task(services, git_repository)
    assignment = await assign(services, created.spec.id)

    # With the deterministic generator the next workspace id is WS-00000003:
    # task id took token 1, the assignment took token 2.
    branch = f"flowmarshal/{created.spec.id.lower()}/ws-00000003"
    await run_git(git_repository, "branch", branch)

    with pytest.raises(WorkspaceError, match="already exists"):
        await prepare(services, created.spec.id, assignment.assignment_id)


async def test_an_existing_path_is_refused(services, git_repository, workspace_paths):
    created = await make_task(services, git_repository)
    assignment = await assign(services, created.spec.id)

    planned = workspace_paths.workspace_dir(git_repository, created.spec.id, "WS-00000003")
    planned.mkdir(parents=True)

    with pytest.raises(WorkspaceError, match="already exists"):
        await prepare(services, created.spec.id, assignment.assignment_id)


async def test_a_missing_base_commit_is_refused(services, git_repository):
    """Rewriting history can make a recorded commit unreachable."""
    created = await make_task(services, git_repository)
    assignment = await assign(services, created.spec.id)

    spec_file = services.repository.paths(created.spec.id).task_file
    text = spec_file.read_text(encoding="utf-8")
    unreachable = "deadbeef" * 5  # 40 hex characters that no object has
    spec_file.write_text(
        text.replace(created.spec.repository.base_commit or "", unreachable), encoding="utf-8"
    )

    with pytest.raises(WorkspaceError, match="no longer exists"):
        await prepare(services, created.spec.id, assignment.assignment_id)


async def test_an_overlong_path_is_refused(
    services_factory, git_client, git_repository, storage_layout
):
    services = services_factory(
        git_client,
        paths=WorkspacePathPolicy(root=storage_layout.root / "w", warning_threshold=1),
    )
    created = await make_task(services, git_repository)
    assignment = await assign(services, created.spec.id)

    with pytest.raises(WorkspacePathTooLongError) as excinfo:
        await prepare(services, created.spec.id, assignment.assignment_id)

    assert "workspace.root" in str(excinfo.value)


async def test_preparing_for_an_unknown_assignment_is_refused(services, git_repository):
    created = await make_task(services, git_repository)

    with pytest.raises(Exception, match="does not belong to task"):
        await prepare(services, created.spec.id, "ASG-99999999")


# --------------------------------------------------------------------------- #
# Compensation
# --------------------------------------------------------------------------- #


async def test_a_failure_after_creation_rolls_the_worktree_back(
    services, git_client, git_repository, monkeypatch
):
    created = await make_task(services, git_repository)
    assignment = await assign(services, created.spec.id)

    async def explode(*_args: object, **_kwargs: object) -> None:
        msg = "event store is on fire"
        raise OSError(msg)

    # Patched on the class: the store uses __slots__, so instances take no
    # extra attributes. Both earlier appends have already happened.
    monkeypatch.setattr(JsonlEventStore, "append", explode)

    with pytest.raises(OSError, match="on fire"):
        await prepare(services, created.spec.id, assignment.assignment_id)

    # Git is back where it started: no worktree, no branch.
    worktrees = await git_client.list_worktrees(git_repository)
    assert len(worktrees) == 1, "only the main checkout should remain"
    assert not await git_client.branch_exists(
        git_repository, f"flowmarshal/{created.spec.id.lower()}/ws-00000003"
    )


async def test_a_failed_rollback_reports_exactly_what_is_left(
    services, git_repository, monkeypatch
):
    created = await make_task(services, git_repository)
    assignment = await assign(services, created.spec.id)

    async def explode_append(*_args: object, **_kwargs: object) -> None:
        msg = "event store is on fire"
        raise OSError(msg)

    async def explode_remove(*_args: object, **_kwargs: object) -> None:
        raise GitCommandError("worktree remove", "the directory is locked")

    monkeypatch.setattr(JsonlEventStore, "append", explode_append)
    monkeypatch.setattr(GitCliClient, "remove_worktree", explode_remove)

    with pytest.raises(WorkspaceCompensationError) as excinfo:
        await prepare(services, created.spec.id, assignment.assignment_id)

    message = str(excinfo.value)
    assert "could not be recorded" in message
    assert "git worktree remove --force" in message
    assert "git branch --delete" in message
    assert "reconcile" in message
    # The orphan is named, not hidden.
    assert "ws-00000003" in message


# --------------------------------------------------------------------------- #
# Concurrency
# --------------------------------------------------------------------------- #


async def test_two_concurrent_preparations_produce_two_workspaces(services, git_repository):
    created = await make_task(services, git_repository)
    first = await assign(services, created.spec.id)
    second = await assign(services, created.spec.id)

    results = await asyncio.gather(
        prepare(services, created.spec.id, first.assignment_id),
        prepare(services, created.spec.id, second.assignment_id),
    )

    ids = {item.workspace.id for item in results}
    branches = {item.workspace.branch_name for item in results}
    paths = {str(item.workspace.worktree_path) for item in results}

    assert len(ids) == 2
    assert len(branches) == 2, "two workspaces must never share a branch"
    assert len(paths) == 2


async def test_two_concurrent_preparations_of_one_assignment_yield_one_workspace(
    services, git_repository
):
    created = await make_task(services, git_repository)
    assignment = await assign(services, created.spec.id)

    results = await asyncio.gather(
        prepare(services, created.spec.id, assignment.assignment_id),
        prepare(services, created.spec.id, assignment.assignment_id),
        return_exceptions=True,
    )

    successes = [item for item in results if not isinstance(item, BaseException)]
    failures = [item for item in results if isinstance(item, BaseException)]

    assert len(successes) == 1
    assert len(failures) == 1
    assert isinstance(failures[0], WorkspaceAlreadyExistsError)

    state = await services.project(created.spec.id)
    assert len(state.live_workspaces) == 1


async def test_independent_tasks_do_not_block_each_other(services, git_repository):
    first = await make_task(services, git_repository, title="Uno")
    second = await make_task(services, git_repository, title="Dos")
    a = await assign(services, first.spec.id)
    b = await assign(services, second.spec.id)

    results = await asyncio.gather(
        prepare(services, first.spec.id, a.assignment_id),
        prepare(services, second.spec.id, b.assignment_id),
    )

    assert len({item.workspace.id for item in results}) == 2


# --------------------------------------------------------------------------- #
# Starting and checkpointing inside the worktree
# --------------------------------------------------------------------------- #


async def test_start_runs_the_agent_in_the_worktree(services, git_repository, fake_agent):
    created = await make_task(services, git_repository)
    assignment = await assign(services, created.spec.id)
    prepared = await prepare(services, created.spec.id, assignment.assignment_id)

    started = await StartAssignmentService(services, paths=services.workspace_paths).start_existing(
        created.spec.id, assignment.assignment_id
    )

    assert started.assignment.status is AssignmentStatus.RUNNING
    assert started.workspace is not None
    assert started.workspace.id == prepared.workspace.id
    assert started.execution.workspace == prepared.workspace.worktree_path
    assert fake_agent.started_executions[0].workspace == prepared.workspace.worktree_path


async def test_starting_without_a_workspace_is_refused(services, git_repository):
    created = await make_task(services, git_repository)
    assignment = await assign(services, created.spec.id)

    with pytest.raises(WorkspaceError, match="has no workspace yet"):
        await StartAssignmentService(services, paths=services.workspace_paths).start_existing(
            created.spec.id, assignment.assignment_id
        )


async def test_a_checkpoint_captures_the_worktree_not_the_checkout(services, git_repository):
    created = await make_task(services, git_repository)
    assignment = await assign(services, created.spec.id)
    prepared = await prepare(services, created.spec.id, assignment.assignment_id)
    await StartAssignmentService(services, paths=services.workspace_paths).start_existing(
        created.spec.id, assignment.assignment_id
    )

    (prepared.workspace.worktree_path / "solo aqui.txt").write_text("x\n", encoding="utf-8")
    (git_repository / "solo en el checkout.txt").write_text("y\n", encoding="utf-8")

    captured = await CreateCheckpointService(services).execute(
        created.spec.id, assignment.assignment_id
    )
    manifest = captured.checkpoint.manifest

    assert manifest.workspace_id == prepared.workspace.id
    assert manifest.branch_name == prepared.workspace.branch_name
    assert "solo aqui.txt" in manifest.git.untracked_files
    assert "solo en el checkout.txt" not in manifest.git.untracked_files


# --------------------------------------------------------------------------- #
# Handoff reuses the workspace
# --------------------------------------------------------------------------- #


async def test_a_handoff_keeps_the_workspace_and_creates_no_worktree(
    two_agent_services, git_client, git_repository
):
    services = two_agent_services
    created = await make_task(services, git_repository)
    started = await StartAssignmentService(services, paths=services.workspace_paths).execute(
        created.spec.id, "fake"
    )
    workspace = started.workspace
    assert workspace is not None

    (workspace.worktree_path / "en curso.txt").write_text("wip\n", encoding="utf-8")
    before = await git_client.list_worktrees(git_repository)

    result = await HandoffService(services).execute(
        created.spec.id,
        source_assignment_id=started.assignment.assignment_id,
        target_agent_id="codex",
        reason="Limite de uso",
    )

    after = await git_client.list_worktrees(git_repository)
    assert len(after) == len(before), "a handoff must not create another worktree"

    state = await services.project(created.spec.id)
    target = state.assignment(result.target.assignment_id)
    updated = state.workspace(workspace.id)
    assert target is not None
    assert updated is not None
    assert target.workspace_id == workspace.id
    assert target.status is AssignmentStatus.READY
    assert result.source.status is AssignmentStatus.HANDED_OFF
    assert updated.active_assignment_id == target.assignment_id
    # The uncommitted work is still there for the incoming session.
    assert (workspace.worktree_path / "en curso.txt").is_file()


async def test_the_same_agent_can_continue_in_the_same_workspace(services, git_repository):
    created = await make_task(services, git_repository)
    started = await StartAssignmentService(services, paths=services.workspace_paths).execute(
        created.spec.id, "fake"
    )

    result = await HandoffService(services).execute(
        created.spec.id,
        source_assignment_id=started.assignment.assignment_id,
        target_agent_id="fake",
    )

    assert result.target.agent_id == "fake"
    assert result.target.assignment_id != result.source.assignment_id
    assert result.target.workspace_id == result.source.workspace_id


# --------------------------------------------------------------------------- #
# Removal
# --------------------------------------------------------------------------- #


async def remover(services):
    return RemoveWorkspaceService(services, paths=services.workspace_paths)


async def test_a_clean_workspace_is_removed_and_its_branch_kept(
    services, git_client, git_repository
):
    created = await make_task(services, git_repository)
    prepared = await prepare(
        services, created.spec.id, (await assign(services, created.spec.id)).assignment_id
    )
    path = prepared.workspace.worktree_path

    removed = await (await remover(services)).execute(created.spec.id, prepared.workspace.id)

    assert removed.workspace.status is WorkspaceStatus.REMOVED
    assert not removed.branch_deleted
    assert not path.exists()
    assert await git_client.branch_exists(git_repository, prepared.workspace.branch_name)
    assert await git_client.worktree_at(git_repository, path) is None


async def test_a_dirty_workspace_is_refused_without_force(services, git_repository):
    created = await make_task(services, git_repository)
    prepared = await prepare(
        services, created.spec.id, (await assign(services, created.spec.id)).assignment_id
    )
    (prepared.workspace.worktree_path / "README.md").write_text("# cambiado\n", encoding="utf-8")

    with pytest.raises(WorkspaceDirtyError) as excinfo:
        await (await remover(services)).execute(created.spec.id, prepared.workspace.id)

    assert "would discard them" in str(excinfo.value)
    assert prepared.workspace.worktree_path.is_dir(), "nothing should have been removed"


async def test_a_dirty_workspace_is_removed_with_force(services, git_repository):
    created = await make_task(services, git_repository)
    prepared = await prepare(
        services, created.spec.id, (await assign(services, created.spec.id)).assignment_id
    )
    (prepared.workspace.worktree_path / "README.md").write_text("# cambiado\n", encoding="utf-8")

    removed = await (await remover(services)).execute(
        created.spec.id, prepared.workspace.id, force=True, reason="ya no hace falta"
    )

    assert removed.forced
    assert removed.pending_changes >= 1
    assert not prepared.workspace.worktree_path.exists()


async def test_the_branch_is_deleted_only_when_asked(services, git_client, git_repository):
    created = await make_task(services, git_repository)
    prepared = await prepare(
        services, created.spec.id, (await assign(services, created.spec.id)).assignment_id
    )

    removed = await (await remover(services)).execute(
        created.spec.id, prepared.workspace.id, delete_branch=True
    )

    assert removed.branch_deleted
    assert not await git_client.branch_exists(git_repository, prepared.workspace.branch_name)


async def test_a_branch_with_unmerged_commits_is_kept(services, run_git, git_repository):
    created = await make_task(services, git_repository)
    prepared = await prepare(
        services, created.spec.id, (await assign(services, created.spec.id)).assignment_id
    )
    worktree = prepared.workspace.worktree_path
    (worktree / "trabajo.txt").write_text("hecho\n", encoding="utf-8")
    await run_git(worktree, "add", "trabajo.txt")
    await run_git(worktree, "commit", "-m", "Work in progress")

    removed = await (await remover(services)).execute(
        created.spec.id, prepared.workspace.id, delete_branch=True
    )

    # git refuses to drop unmerged work, and that refusal is the right outcome.
    assert not removed.branch_deleted
    assert removed.branch_kept_reason is not None


@pytest.mark.parametrize(
    ("branch", "kwargs", "expected"),
    [
        ("main", {}, "outside the FlowMarshal namespace"),
        ("feature/algo", {}, "outside the FlowMarshal namespace"),
        ("flowmarshal/t/develop", {"base_branch": "flowmarshal/t/develop"}, "base branch"),
        (
            "flowmarshal/t/ws-1",
            {"checked_out_at": Path("C:\\w\\otro")},
            "still checked out",
        ),
        ("flowmarshal/t/ws-1", {"other_users": ("WS-9",)}, "WS-9 also uses it"),
    ],
)
def test_branch_deletion_guards(branch: str, kwargs: dict[str, object], expected: str) -> None:
    """The last thing standing between --delete-branch and losing commits."""
    arguments: dict[str, object] = {
        "policy": BranchNamePolicy(),
        "base_branch": None,
        "checked_out_at": None,
    }
    arguments.update(kwargs)

    with pytest.raises(BranchProtectedError) as excinfo:
        ensure_branch_is_deletable(branch, **arguments)  # type: ignore[arg-type]

    assert expected in str(excinfo.value)


def test_a_workspace_branch_passes_every_guard() -> None:
    ensure_branch_is_deletable(
        "flowmarshal/fm-20260806-ab12cd34/ws-ef56gh78",
        policy=BranchNamePolicy(),
        base_branch="main",
        checked_out_at=None,
    )


async def test_removing_an_unknown_workspace_is_refused(services, git_repository):
    created = await make_task(services, git_repository)

    with pytest.raises(WorkspaceNotFoundError):
        await (await remover(services)).execute(created.spec.id, "WS-99999999")


async def test_removing_twice_is_refused(services, git_repository):
    created = await make_task(services, git_repository)
    prepared = await prepare(
        services, created.spec.id, (await assign(services, created.spec.id)).assignment_id
    )
    await (await remover(services)).execute(created.spec.id, prepared.workspace.id)

    with pytest.raises(WorkspaceError, match="already removed"):
        await (await remover(services)).execute(created.spec.id, prepared.workspace.id)


async def test_removal_survives_a_directory_deleted_by_hand(services, git_repository):
    created = await make_task(services, git_repository)
    prepared = await prepare(
        services, created.spec.id, (await assign(services, created.spec.id)).assignment_id
    )
    shutil.rmtree(prepared.workspace.worktree_path)

    removed = await (await remover(services)).execute(created.spec.id, prepared.workspace.id)

    assert removed.workspace.status is WorkspaceStatus.REMOVED


async def test_history_and_checkpoints_survive_removal(services, git_repository):
    created = await make_task(services, git_repository)
    started = await StartAssignmentService(services, paths=services.workspace_paths).execute(
        created.spec.id, "fake"
    )
    captured = await CreateCheckpointService(services).execute(
        created.spec.id, started.assignment.assignment_id
    )
    assert started.workspace is not None

    await (await remover(services)).execute(created.spec.id, started.workspace.id)

    state = await services.project(created.spec.id)
    assert len(state.checkpoints) == 1
    assert captured.checkpoint.directory.is_dir()
    assert state.assignment(started.assignment.assignment_id) is not None


# --------------------------------------------------------------------------- #
# Reconciliation
# --------------------------------------------------------------------------- #


async def reconcile(services, task_id: str, *, repair: bool = False):
    return await ReconcileWorkspacesService(services, paths=services.workspace_paths).execute(
        task_id, repair=repair
    )


async def test_a_healthy_task_reconciles_clean(services, git_repository):
    created = await make_task(services, git_repository)
    await prepare(
        services, created.spec.id, (await assign(services, created.spec.id)).assignment_id
    )

    report = await reconcile(services, created.spec.id)

    assert report.is_consistent
    assert report.divergences == ()
    assert report.checked_workspaces == 1


async def test_a_deleted_directory_is_reported_as_missing(services, git_repository, run_git):
    created = await make_task(services, git_repository)
    prepared = await prepare(
        services, created.spec.id, (await assign(services, created.spec.id)).assignment_id
    )
    shutil.rmtree(prepared.workspace.worktree_path)
    await run_git(git_repository, "worktree", "prune")

    report = await reconcile(services, created.spec.id)

    assert not report.is_consistent
    kinds = {item.kind for item in report.divergences}
    assert DivergenceKind.MISSING_WORKTREE in kinds


async def test_check_does_not_modify_anything(services, git_repository):
    created = await make_task(services, git_repository)
    prepared = await prepare(
        services, created.spec.id, (await assign(services, created.spec.id)).assignment_id
    )
    document = services.repository.paths(created.spec.id).workspace_file(prepared.workspace.id)
    document.unlink()

    report = await reconcile(services, created.spec.id)

    assert not report.is_consistent
    assert report.repaired == ()
    assert not document.exists(), "--check must not write"


async def test_repair_rewrites_stale_metadata(services, git_repository):
    created = await make_task(services, git_repository)
    prepared = await prepare(
        services, created.spec.id, (await assign(services, created.spec.id)).assignment_id
    )
    document = services.repository.paths(created.spec.id).workspace_file(prepared.workspace.id)
    document.unlink()

    report = await reconcile(services, created.spec.id, repair=True)

    assert document.is_file()
    assert report.repaired
    reloaded = await services.workspaces.load(created.spec.id, prepared.workspace.id)
    assert reloaded == prepared.workspace


async def test_repair_marks_a_missing_workspace_without_deleting_anything(
    services, git_client, git_repository, run_git
):
    created = await make_task(services, git_repository)
    prepared = await prepare(
        services, created.spec.id, (await assign(services, created.spec.id)).assignment_id
    )
    shutil.rmtree(prepared.workspace.worktree_path)
    await run_git(git_repository, "worktree", "prune")

    report = await reconcile(services, created.spec.id, repair=True)

    stored = await services.workspaces.load(created.spec.id, prepared.workspace.id)
    assert stored is not None
    assert stored.status is WorkspaceStatus.MISSING
    # Nothing destructive happened: the branch is still there.
    assert await git_client.branch_exists(git_repository, prepared.workspace.branch_name)
    assert any("nothing was deleted" in note for note in report.notes)


async def test_a_moved_worktree_is_reported_as_a_path_mismatch(
    services, run_git, git_repository, workspace_paths
):
    created = await make_task(services, git_repository)
    prepared = await prepare(
        services, created.spec.id, (await assign(services, created.spec.id)).assignment_id
    )
    moved = workspace_paths.root / "movido"
    await run_git(
        git_repository, "worktree", "move", str(prepared.workspace.worktree_path), str(moved)
    )

    report = await reconcile(services, created.spec.id)

    kinds = {item.kind for item in report.divergences}
    assert DivergenceKind.PATH_MISMATCH in kinds
    assert not any(item.repairable for item in report.divergences)


async def test_an_orphaned_worktree_under_the_managed_root_is_reported(
    services, run_git, git_repository, workspace_paths
):
    created = await make_task(services, git_repository)
    stray = workspace_paths.root / "huerfano"
    await run_git(git_repository, "worktree", "add", "-b", "suelta", str(stray))

    report = await reconcile(services, created.spec.id)

    kinds = {item.kind for item in report.divergences}
    assert DivergenceKind.ORPHANED_WORKTREE in kinds


async def test_a_worktree_outside_the_managed_root_is_ignored(
    services, run_git, git_repository, path_with_spaces
):
    created = await make_task(services, git_repository)
    outside = path_with_spaces / "mio propio"
    await run_git(git_repository, "worktree", "add", "-b", "personal", str(outside))

    report = await reconcile(services, created.spec.id)

    assert report.is_consistent, "a worktree the user made elsewhere is not our business"


# --------------------------------------------------------------------------- #
# Queries
# --------------------------------------------------------------------------- #


async def test_listing_pairs_recorded_state_with_git(services, git_repository):
    created = await make_task(services, git_repository)
    prepared = await prepare(
        services, created.spec.id, (await assign(services, created.spec.id)).assignment_id
    )
    (prepared.workspace.worktree_path / "sucio.txt").write_text("x\n", encoding="utf-8")

    views = await ListWorkspacesService(services, paths=services.workspace_paths).execute(
        created.spec.id
    )

    assert len(views) == 1
    view = views[0]
    assert view.exists
    assert view.branch_matches
    assert view.is_dirty
    assert view.observed_status is WorkspaceStatus.DIRTY
    assert view.workspace.status is WorkspaceStatus.READY, "the recorded status is unchanged"


async def test_showing_a_workspace_lists_its_line_of_work(two_agent_services, git_repository):
    services = two_agent_services
    created = await make_task(services, git_repository)
    started = await StartAssignmentService(services, paths=services.workspace_paths).execute(
        created.spec.id, "fake"
    )
    assert started.workspace is not None
    await HandoffService(services).execute(
        created.spec.id,
        source_assignment_id=started.assignment.assignment_id,
        target_agent_id="codex",
    )

    detail = await ShowWorkspaceService(services, paths=services.workspace_paths).execute(
        created.spec.id, started.workspace.id
    )

    assert len(detail.assignments) == 2
    assert len(detail.checkpoints) == 1
    assert detail.divergences == ()


async def test_showing_an_unknown_workspace_is_refused(services, git_repository):
    created = await make_task(services, git_repository)

    with pytest.raises(WorkspaceNotFoundError):
        await ShowWorkspaceService(services, paths=services.workspace_paths).execute(
            created.spec.id, "WS-99999999"
        )


# --------------------------------------------------------------------------- #
# Integration workspace
# --------------------------------------------------------------------------- #


async def test_an_integration_workspace_is_prepared_without_merging(services, git_repository):
    created = await make_task(services, git_repository)

    prepared = await prepare(services, created.spec.id, kind=WorkspaceKind.INTEGRATION)

    assert prepared.workspace.kind is WorkspaceKind.INTEGRATION
    assert prepared.workspace.branch_name.endswith("/integration")
    assert prepared.workspace.active_assignment_id is None
    assert prepared.assignment is None
    assert prepared.workspace.worktree_path.is_dir()


async def test_only_one_integration_workspace_may_be_active(services, git_repository):
    created = await make_task(services, git_repository)
    await prepare(services, created.spec.id, kind=WorkspaceKind.INTEGRATION)

    with pytest.raises(WorkspaceError, match="already has an integration workspace"):
        await prepare(services, created.spec.id, kind=WorkspaceKind.INTEGRATION)


# --------------------------------------------------------------------------- #
# Storage isolation
# --------------------------------------------------------------------------- #


async def test_nothing_is_written_outside_the_temporary_storage(
    services, git_repository, isolated_storage_root, workspace_paths, tmp_path_factory
):
    """Regression guard for the phase 2 finding about platformdirs on Windows.

    Setting ``%LOCALAPPDATA%`` does not redirect platformdirs there, so the
    explicit ``FLOWMARSHAL_STORAGE_ROOT`` override is what keeps a test run off
    the developer's own machine. This exercises a full worktree cycle and then
    proves every path it produced is under pytest's temporary directory.
    """
    from flowmarshal.config.paths import default_storage_root

    sandbox = tmp_path_factory.getbasetemp()

    created = await make_task(services, git_repository)
    started = await StartAssignmentService(services, paths=services.workspace_paths).execute(
        created.spec.id, "fake"
    )
    assert started.workspace is not None
    captured = await CreateCheckpointService(services).execute(
        created.spec.id, started.assignment.assignment_id
    )
    await (await remover(services)).execute(created.spec.id, started.workspace.id)

    written = [
        started.workspace.worktree_path,
        services.repository.paths(created.spec.id).root,
        captured.checkpoint.directory,
        workspace_paths.root,
        isolated_storage_root,
        # The value FlowMarshal would use with no explicit configuration.
        default_storage_root(),
    ]
    for path in written:
        assert path.is_relative_to(sandbox), f"{path} escaped the test sandbox"

    assert default_storage_root() == isolated_storage_root
