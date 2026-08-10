"""The whole phase 2 lifecycle against real, temporary Git repositories.

create -> start -> checkpoint -> handoff -> rebuild, with the fake agent only.
No real agent CLI is ever launched.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from flowmarshal.agents.fake import FakeAgentAdapter
from flowmarshal.application.create_checkpoint import CreateCheckpointService
from flowmarshal.application.create_task import CreateTaskService, NewTaskRequest
from flowmarshal.application.handoff import HandoffService
from flowmarshal.application.queries import ListTasksService, ReadEventsService, ShowTaskService
from flowmarshal.application.rebuild_state import RebuildTaskStateService
from flowmarshal.application.start_assignment import StartAssignmentService
from flowmarshal.domain.assignments import AssignmentStatus
from flowmarshal.domain.checkpoints import CheckpointManifest
from flowmarshal.domain.events import EventType
from flowmarshal.domain.tasks import TaskStatus
from flowmarshal.errors import (
    AgentNotExecutableError,
    AssignmentNotFoundError,
    AssignmentNotTransferableError,
    CheckpointError,
    NotAGitRepositoryError,
    TaskNotFoundError,
    UnknownAgentError,
    WorkspaceError,
)

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

NON_ASCII_NAME = "cañón integración.txt"
SPACED_NAME = "informe de ventas.txt"


@pytest.fixture
def services(services_factory, git_client):
    """Only ``fake`` is executable."""
    return services_factory(git_client)


@pytest.fixture
def two_agent_services(services_factory, git_client, fixed_clock):
    """Both ``fake`` and ``codex`` are executable.

    ``codex`` is impersonated by a second fake adapter: a relay needs two
    agents, and phase 2 must be able to test one without launching a real CLI.
    """
    return services_factory(
        git_client,
        agents=[
            FakeAgentAdapter(clock=fixed_clock),
            FakeAgentAdapter(agent_id="codex", clock=fixed_clock),
        ],
    )


async def create_task(services, repository: Path, **overrides: object):
    request = NewTaskRequest(
        title=overrides.pop("title", "Implementar gestion de devoluciones"),
        cwd=overrides.pop("cwd", repository),
        **overrides,
    )
    return await CreateTaskService(services).execute(request)


async def start(services, task_id: str, agent: str = "fake"):
    return await StartAssignmentService(services).execute(task_id, agent)


async def worktree_of(services, task_id: str, assignment_id: str) -> Path:
    """Where an assignment's agent actually works.

    From phase 3 this is an isolated worktree, never the main checkout, so a
    test that wants the agent to see a change must make it here.
    """
    state = await services.project(task_id)
    workspace = state.workspace_for(assignment_id)
    assert workspace is not None, "the assignment has no workspace"
    return workspace.worktree_path


# --------------------------------------------------------------------------- #
# task create
# --------------------------------------------------------------------------- #


async def test_creates_a_task_anchored_to_the_repository(services, git_repository) -> None:
    created = await create_task(
        services,
        git_repository,
        description="Backend y validaciones",
        acceptance_criteria=("La operacion se persiste", "Existen pruebas"),
        constraints=("No realizar push",),
    )

    spec = created.spec
    assert spec.id.startswith("FM-20260806-")
    assert spec.title == "Implementar gestion de devoluciones"
    assert spec.description == "Backend y validaciones"
    assert spec.repository.root.resolve() == git_repository.resolve()
    assert spec.repository.base_branch == "main"
    assert spec.repository.base_commit is not None
    assert len(spec.repository.base_commit) == 40
    assert spec.acceptance_criteria == ["La operacion se persiste", "Existen pruebas"]
    assert spec.constraints == ["No realizar push"]

    assert created.state.status is TaskStatus.CREATED
    assert created.state.last_sequence == 1
    assert created.paths.task_file.is_file()
    assert created.paths.events_file.is_file()
    assert created.paths.state_file.is_file()


async def test_ids_are_deterministic_with_a_fake_generator(services, git_repository) -> None:
    first = await create_task(services, git_repository, title="Primera")
    second = await create_task(services, git_repository, title="Segunda")

    assert first.spec.id == "FM-20260806-00000001"
    assert second.spec.id == "FM-20260806-00000002"


async def test_repeated_criteria_and_constraints_are_deduplicated(services, git_repository) -> None:
    created = await create_task(
        services,
        git_repository,
        acceptance_criteria=("Existen pruebas", "Existen pruebas", "  Existen pruebas  ", ""),
        constraints=("No push", "No push"),
    )

    assert created.spec.acceptance_criteria == ["Existen pruebas"]
    assert created.spec.constraints == ["No push"]


async def test_creating_outside_a_repository_is_refused(services, path_with_spaces) -> None:
    outside = path_with_spaces / "sin repositorio"
    outside.mkdir()

    with pytest.raises(NotAGitRepositoryError) as excinfo:
        await create_task(services, outside)

    assert "not inside a Git repository" in str(excinfo.value)


async def test_a_repository_without_commits_is_supported(services, empty_repository) -> None:
    created = await create_task(services, empty_repository)

    assert created.spec.repository.base_commit is None
    assert created.spec.repository.base_branch == "main"


async def test_a_detached_head_is_supported(services, run_git, git_repository) -> None:
    head = (await run_git(git_repository, "rev-parse", "HEAD")).strip()
    await run_git(git_repository, "checkout", "--detach", head)

    created = await create_task(services, git_repository)

    assert created.spec.repository.base_branch is None
    assert created.spec.repository.base_commit == head


async def test_a_subdirectory_resolves_to_the_repository_root(services, git_repository) -> None:
    nested = git_repository / "src main" / "java"
    nested.mkdir(parents=True)

    created = await create_task(services, git_repository, cwd=nested)

    assert created.spec.repository.root.resolve() == git_repository.resolve()


async def test_the_contract_round_trips_through_yaml(services, git_repository) -> None:
    created = await create_task(services, git_repository, title="Acentos: cañón e integración")

    payload = yaml.safe_load(created.paths.task_file.read_text(encoding="utf-8"))

    assert payload["title"] == "Acentos: cañón e integración"
    assert payload["schema_version"] == 1
    assert payload["created_at"].endswith("Z")

    reloaded = await services.repository.load_spec(created.spec.id)
    assert reloaded == created.spec


# --------------------------------------------------------------------------- #
# task start
# --------------------------------------------------------------------------- #


async def test_starting_an_assignment_activates_the_task(services, git_repository) -> None:
    created = await create_task(services, git_repository)

    started = await start(services, created.spec.id)

    assert started.assignment.status is AssignmentStatus.RUNNING
    assert started.assignment.agent_id == "fake"
    assert started.state.status is TaskStatus.ACTIVE
    assert started.execution.execution_id == started.assignment.execution_id
    assert started.briefing_path.is_file()

    briefing = started.briefing_path.read_text(encoding="utf-8")
    assert created.spec.title in briefing
    assert str(git_repository) in briefing


async def test_starting_records_the_full_lifecycle(services, git_repository) -> None:
    """``--agent`` is a convenience path over three explicit steps."""
    created = await create_task(services, git_repository)
    await start(services, created.spec.id)

    events = await services.read_events(created.spec.id)

    assert [item.event_type for item in events] == [
        EventType.TASK_CREATED,
        EventType.ASSIGNMENT_CREATED,
        EventType.WORKSPACE_PREPARED,
        EventType.TASK_STATUS_CHANGED,
        EventType.ASSIGNMENT_STARTED,
    ]


async def test_a_second_assignment_does_not_repeat_the_status_change(
    services, git_repository
) -> None:
    created = await create_task(services, git_repository)
    await start(services, created.spec.id)
    await start(services, created.spec.id)

    events = await services.read_events(created.spec.id)
    changes = [e for e in events if e.event_type is EventType.TASK_STATUS_CHANGED]

    assert len(changes) == 1


async def test_an_unknown_agent_is_refused(services, git_repository) -> None:
    created = await create_task(services, git_repository)

    with pytest.raises(UnknownAgentError):
        await start(services, created.spec.id, "gemini")


async def test_a_real_agent_is_not_driven_in_process(services, git_repository) -> None:
    """``task start`` is the in-process path; real CLIs run through ``flowmarshal run``."""
    created = await create_task(services, git_repository)

    with pytest.raises(AgentNotExecutableError) as excinfo:
        await start(services, created.spec.id, "claude")

    assert "external processes" in str(excinfo.value)


async def test_an_unknown_task_is_refused(services) -> None:
    with pytest.raises(TaskNotFoundError):
        await start(services, "FM-20260806-99999999")


async def test_a_failing_agent_records_no_start(services_factory, git_client, git_repository):
    """The assignment and its workspace survive; only the start is not recorded."""
    services = services_factory(git_client, agent=FakeAgentAdapter(start_failure="quota reached"))
    created = await create_task(services, git_repository)

    with pytest.raises(Exception, match="quota reached"):
        await start(services, created.spec.id)

    events = await services.read_events(created.spec.id)
    assert not any(item.event_type is EventType.ASSIGNMENT_STARTED for item in events)

    state = await services.project(created.spec.id)
    assert len(state.assignments) == 1
    assert state.assignments[0].status is AssignmentStatus.READY
    assert state.assignments[0].workspace_id is not None


# --------------------------------------------------------------------------- #
# checkpoint create
# --------------------------------------------------------------------------- #


async def test_checkpoint_on_a_clean_workspace(services, git_repository) -> None:
    created = await create_task(services, git_repository)
    started = await start(services, created.spec.id)
    workspace = started.workspace
    assert workspace is not None

    captured = await CreateCheckpointService(services).execute(
        created.spec.id, started.assignment.assignment_id
    )

    manifest = captured.checkpoint.manifest
    # Evidence comes from the isolated worktree, on its own branch.
    assert manifest.workspace_id == workspace.id
    assert manifest.worktree_path == workspace.worktree_path
    assert manifest.branch_name == workspace.branch_name
    assert manifest.git.branch == workspace.branch_name
    assert manifest.git.branch != "main"
    assert manifest.git.repository_root == workspace.worktree_path

    assert manifest.git.has_commits
    assert not manifest.git.is_detached
    assert manifest.git.changes == []
    assert not manifest.git.is_dirty
    assert manifest.working_patch is None
    assert manifest.staged_patch is None
    assert manifest.contribution.agent_id == "fake"
    assert manifest.verification.results == []

    assert (captured.checkpoint.directory / "checkpoint.yaml").is_file()
    assert not (captured.checkpoint.directory / "working.patch").exists()


async def test_checkpoint_captures_modified_staged_and_untracked_files(
    services, run_git, git_repository
) -> None:
    created = await create_task(services, git_repository)
    started = await start(services, created.spec.id)

    # Changes are made where the agent works, not in the user's checkout.
    worktree = await worktree_of(services, created.spec.id, started.assignment.assignment_id)
    (worktree / "README.md").write_text("# changed\n", encoding="utf-8")
    (worktree / SPACED_NAME).write_text("staged content\n", encoding="utf-8")
    await run_git(worktree, "add", SPACED_NAME)
    (worktree / NON_ASCII_NAME).write_text("untracked\n", encoding="utf-8")

    captured = await CreateCheckpointService(services).execute(
        created.spec.id, started.assignment.assignment_id
    )

    git = captured.checkpoint.manifest.git
    assert git.is_dirty
    assert "README.md" in git.modified_files
    assert SPACED_NAME in git.staged_files
    assert NON_ASCII_NAME in git.untracked_files

    directory = captured.checkpoint.directory
    assert (directory / "working.patch").is_file()
    assert (directory / "staged.patch").is_file()
    assert git.working_patch_bytes > 0
    assert git.staged_patch_bytes > 0

    working = (directory / "working.patch").read_bytes()
    assert b"README.md" in working
    staged = (directory / "staged.patch").read_bytes()
    assert SPACED_NAME.encode("utf-8") in staged


async def test_checkpoint_stores_patches_outside_the_manifest(services, git_repository) -> None:
    created = await create_task(services, git_repository)
    started = await start(services, created.spec.id)
    worktree = await worktree_of(services, created.spec.id, started.assignment.assignment_id)
    (worktree / "README.md").write_text("# changed\n", encoding="utf-8")

    captured = await CreateCheckpointService(services).execute(
        created.spec.id, started.assignment.assignment_id
    )

    raw = (captured.checkpoint.directory / "checkpoint.yaml").read_text(encoding="utf-8")
    payload = yaml.safe_load(raw)

    assert payload["working_patch"] == "working.patch"
    assert "diff --git" not in raw, "patches must not be embedded in the manifest"
    reloaded = CheckpointManifest.model_validate(payload)
    assert reloaded == captured.checkpoint.manifest


async def test_a_repository_without_commits_cannot_be_given_a_workspace(
    services, empty_repository
) -> None:
    """A worktree needs a commit to branch from. The refusal says so."""
    created = await create_task(services, empty_repository)
    assert created.spec.repository.base_commit is None

    with pytest.raises(WorkspaceError) as excinfo:
        await start(services, created.spec.id)

    assert "no commits" in str(excinfo.value)
    assert "still PENDING" in str(excinfo.value)

    state = await services.project(created.spec.id)
    assert state.assignments[0].status is AssignmentStatus.PENDING


async def test_checkpoint_on_a_detached_worktree_head(services, run_git, git_repository) -> None:
    created = await create_task(services, git_repository)
    started = await start(services, created.spec.id)
    worktree = await worktree_of(services, created.spec.id, started.assignment.assignment_id)
    head = (await run_git(worktree, "rev-parse", "HEAD")).strip()
    await run_git(worktree, "checkout", "--detach", head)

    captured = await CreateCheckpointService(services).execute(
        created.spec.id, started.assignment.assignment_id
    )

    git = captured.checkpoint.manifest.git
    assert git.is_detached
    assert git.branch is None
    assert git.head_commit == head


async def test_the_main_checkout_is_never_modified(services, run_git, git_repository) -> None:
    created = await create_task(services, git_repository)
    started = await start(services, created.spec.id)
    worktree = await worktree_of(services, created.spec.id, started.assignment.assignment_id)
    (worktree / "solo en el worktree.txt").write_text("x\n", encoding="utf-8")

    await CreateCheckpointService(services).execute(
        created.spec.id, started.assignment.assignment_id
    )

    assert (await run_git(git_repository, "status", "--porcelain")).strip() == ""
    assert (await run_git(git_repository, "branch", "--show-current")).strip() == "main"
    assert not (git_repository / "solo en el worktree.txt").exists()


async def test_checkpoint_records_an_event_and_updates_the_projection(
    services, git_repository
) -> None:
    created = await create_task(services, git_repository)
    started = await start(services, created.spec.id)

    captured = await CreateCheckpointService(services).execute(
        created.spec.id, started.assignment.assignment_id
    )

    events = await services.read_events(created.spec.id)
    assert events[-1].event_type is EventType.CHECKPOINT_CREATED
    assert captured.state.latest_checkpoint is not None
    assert (
        captured.state.latest_checkpoint.checkpoint_id == captured.checkpoint.manifest.checkpoint_id
    )


async def test_an_unknown_assignment_is_refused(services, git_repository) -> None:
    created = await create_task(services, git_repository)
    await start(services, created.spec.id)

    with pytest.raises(AssignmentNotFoundError) as excinfo:
        await CreateCheckpointService(services).execute(created.spec.id, "ASG-99999999")

    assert "does not belong to task" in str(excinfo.value)


async def test_a_failing_agent_contribution_records_no_event(
    services_factory, git_client, git_repository
) -> None:
    agent = FakeAgentAdapter()
    services = services_factory(git_client, agent=agent)
    created = await create_task(services, git_repository)
    started = await start(services, created.spec.id)

    broken = services_factory(git_client, agent=FakeAgentAdapter(checkpoint_failure="disk on fire"))
    with pytest.raises(CheckpointError, match="disk on fire"):
        await CreateCheckpointService(broken).execute(
            created.spec.id, started.assignment.assignment_id
        )

    events = await services.read_events(created.spec.id)
    assert not any(item.event_type is EventType.CHECKPOINT_CREATED for item in events)


# --------------------------------------------------------------------------- #
# handoff
# --------------------------------------------------------------------------- #


async def test_handoff_moves_work_between_agents(two_agent_services, git_repository) -> None:
    services = two_agent_services
    created = await create_task(services, git_repository)
    started = await start(services, created.spec.id)

    result = await HandoffService(services).execute(
        created.spec.id,
        source_assignment_id=started.assignment.assignment_id,
        target_agent_id="codex",
        reason="Transferencia manual",
    )

    assert result.source.status is AssignmentStatus.HANDED_OFF
    assert result.source.status is not AssignmentStatus.COMPLETED
    assert result.target.status is AssignmentStatus.READY
    assert result.target.agent_id == "codex"
    assert result.target.predecessor_assignment_id == started.assignment.assignment_id
    assert result.target.predecessor_agent_id == "fake"
    assert result.target.source_checkpoint_id == result.checkpoint.checkpoint_id
    assert result.target.handoff_reason == "Transferencia manual"
    assert result.checkpoint.directory.is_dir()


async def test_handoff_is_a_single_event(two_agent_services, git_repository) -> None:
    services = two_agent_services
    created = await create_task(services, git_repository)
    started = await start(services, created.spec.id)

    await HandoffService(services).execute(
        created.spec.id,
        source_assignment_id=started.assignment.assignment_id,
        target_agent_id="codex",
    )

    events = await services.read_events(created.spec.id)
    handoffs = [item for item in events if item.event_type is EventType.HANDOFF_COMPLETED]

    assert len(handoffs) == 1
    payload = handoffs[0].payload
    assert payload.source_final_status is AssignmentStatus.HANDED_OFF
    assert payload.target_agent_id == "codex"
    assert payload.checkpoint_id


async def test_handoff_writes_a_briefing_for_the_incoming_agent(
    two_agent_services, git_repository
) -> None:
    services = two_agent_services
    created = await create_task(services, git_repository)
    started = await start(services, created.spec.id)
    worktree = await worktree_of(services, created.spec.id, started.assignment.assignment_id)
    (worktree / "README.md").write_text("# changed\n", encoding="utf-8")

    result = await HandoffService(services).execute(
        created.spec.id,
        source_assignment_id=started.assignment.assignment_id,
        target_agent_id="codex",
        reason="Limite de uso",
    )

    briefing = services.repository.paths(created.spec.id).prompt_file(result.target.assignment_id)
    text = briefing.read_text(encoding="utf-8")

    assert "## Handover" in text
    assert result.checkpoint.checkpoint_id in text
    assert "Do not assume the previous agent's conclusions are correct." in text
    assert "README.md" in text


async def test_handoff_to_the_same_agent_is_allowed(services, git_repository) -> None:
    """The quota-reset case: a fresh session of the same CLI continues the work."""
    created = await create_task(services, git_repository)
    started = await start(services, created.spec.id)

    result = await HandoffService(services).execute(
        created.spec.id,
        source_assignment_id=started.assignment.assignment_id,
        target_agent_id="fake",
        reason="Limite de uso alcanzado",
    )

    assert result.source.assignment_id != result.target.assignment_id
    assert result.source.status is AssignmentStatus.HANDED_OFF
    assert result.target.status is AssignmentStatus.READY
    assert result.target.agent_id == "fake"
    assert result.target.predecessor_assignment_id == started.assignment.assignment_id


async def test_an_assignment_cannot_be_handed_off_twice(services, git_repository) -> None:
    """The self-reference guard: a source that is already HANDED_OFF is terminal."""
    created = await create_task(services, git_repository)
    started = await start(services, created.spec.id)
    await HandoffService(services).execute(
        created.spec.id,
        source_assignment_id=started.assignment.assignment_id,
        target_agent_id="fake",
    )

    with pytest.raises(AssignmentNotTransferableError):
        await HandoffService(services).execute(
            created.spec.id,
            source_assignment_id=started.assignment.assignment_id,
            target_agent_id="fake",
        )


async def test_handoff_from_an_unknown_assignment_is_refused(services, git_repository) -> None:
    created = await create_task(services, git_repository)
    await start(services, created.spec.id)

    with pytest.raises(AssignmentNotFoundError):
        await HandoffService(services).execute(
            created.spec.id,
            source_assignment_id="ASG-99999999",
            target_agent_id="codex",
        )


async def test_handoff_from_another_task_is_refused(two_agent_services, git_repository) -> None:
    services = two_agent_services
    first = await create_task(services, git_repository, title="Primera")
    second = await create_task(services, git_repository, title="Segunda")
    started = await start(services, first.spec.id)

    with pytest.raises(AssignmentNotFoundError) as excinfo:
        await HandoffService(services).execute(
            second.spec.id,
            source_assignment_id=started.assignment.assignment_id,
            target_agent_id="codex",
        )

    assert second.spec.id in str(excinfo.value)


async def test_handoff_from_a_terminal_assignment_is_refused(
    two_agent_services, git_repository
) -> None:
    services = two_agent_services
    created = await create_task(services, git_repository)
    started = await start(services, created.spec.id)

    first = await HandoffService(services).execute(
        created.spec.id,
        source_assignment_id=started.assignment.assignment_id,
        target_agent_id="codex",
    )

    with pytest.raises(AssignmentNotTransferableError) as excinfo:
        await HandoffService(services).execute(
            created.spec.id,
            source_assignment_id=first.source.assignment_id,
            target_agent_id="codex",
        )

    assert "HANDED_OFF" in str(excinfo.value)


async def test_handoff_to_a_real_agent_is_allowed_from_phase_5(services, git_repository) -> None:
    """The quota case: work moves to another agent, in the same workspace."""
    created = await create_task(services, git_repository)
    started = await start(services, created.spec.id)

    result = await HandoffService(services).execute(
        created.spec.id,
        source_assignment_id=started.assignment.assignment_id,
        target_agent_id="claude",
    )

    assert result.target.agent_id == "claude"
    state = await services.project(created.spec.id)
    source_workspace = state.workspace_for(started.assignment.assignment_id)
    target_workspace = state.workspace_for(result.target.assignment_id)
    assert source_workspace is not None
    assert target_workspace is not None
    assert target_workspace.id == source_workspace.id


async def test_handoff_to_an_unknown_agent_is_refused(services, git_repository) -> None:
    created = await create_task(services, git_repository)
    started = await start(services, created.spec.id)

    with pytest.raises(UnknownAgentError):
        await HandoffService(services).execute(
            created.spec.id,
            source_assignment_id=started.assignment.assignment_id,
            target_agent_id="gemini",
        )


async def test_a_failed_checkpoint_aborts_the_handoff(
    services_factory, git_client, fixed_clock, two_agent_services, git_repository
) -> None:
    working = two_agent_services
    created = await create_task(working, git_repository)
    started = await start(working, created.spec.id)

    broken = services_factory(
        git_client,
        agents=[
            FakeAgentAdapter(checkpoint_failure="git exploded"),
            FakeAgentAdapter(agent_id="codex", clock=fixed_clock),
        ],
    )

    with pytest.raises(CheckpointError, match="git exploded"):
        await HandoffService(broken).execute(
            created.spec.id,
            source_assignment_id=started.assignment.assignment_id,
            target_agent_id="codex",
        )

    events = await working.read_events(created.spec.id)
    assert not any(item.event_type is EventType.HANDOFF_COMPLETED for item in events)
    state = await working.project(created.spec.id)
    assignment = state.assignment(started.assignment.assignment_id)
    assert assignment is not None
    assert assignment.status is AssignmentStatus.RUNNING


# --------------------------------------------------------------------------- #
# rebuild-state and queries
# --------------------------------------------------------------------------- #


async def test_rebuild_reports_a_matching_cache(services, git_repository) -> None:
    created = await create_task(services, git_repository)
    await start(services, created.spec.id)

    outcome = await RebuildTaskStateService(services).execute(created.spec.id, check_only=True)

    assert outcome.matches
    assert outcome.differences == ()
    assert not outcome.written


async def test_rebuild_recreates_a_missing_cache(services, git_repository) -> None:
    created = await create_task(services, git_repository)
    await start(services, created.spec.id)
    created.paths.state_file.unlink()

    outcome = await RebuildTaskStateService(services).execute(created.spec.id)

    assert outcome.cache_missing
    assert outcome.written
    assert created.paths.state_file.is_file()
    assert outcome.projected.status is TaskStatus.ACTIVE


async def test_check_detects_a_stale_cache_without_writing(services, git_repository) -> None:
    created = await create_task(services, git_repository)
    await start(services, created.spec.id)

    stale = yaml.safe_load(created.paths.state_file.read_text(encoding="utf-8"))
    stale["status"] = "CREATED"
    stale["last_sequence"] = 1
    created.paths.state_file.write_text(yaml.safe_dump(stale), encoding="utf-8")
    before = created.paths.state_file.read_bytes()

    outcome = await RebuildTaskStateService(services).execute(created.spec.id, check_only=True)

    assert not outcome.matches
    assert not outcome.written
    assert created.paths.state_file.read_bytes() == before
    assert any("status" in item for item in outcome.differences)


async def test_rebuild_replaces_a_stale_cache(services, git_repository) -> None:
    created = await create_task(services, git_repository)
    await start(services, created.spec.id)
    stale = yaml.safe_load(created.paths.state_file.read_text(encoding="utf-8"))
    stale["status"] = "CREATED"
    created.paths.state_file.write_text(yaml.safe_dump(stale), encoding="utf-8")

    outcome = await RebuildTaskStateService(services).execute(created.spec.id)

    assert outcome.written
    reloaded = await services.repository.load_state(created.spec.id)
    assert reloaded is not None
    assert reloaded.status is TaskStatus.ACTIVE


async def test_rebuild_of_an_unknown_task_is_refused(services) -> None:
    with pytest.raises(TaskNotFoundError):
        await RebuildTaskStateService(services).execute("FM-20260806-99999999")


async def test_state_yaml_is_replaced_atomically(services, git_repository) -> None:
    """No temporary files are left behind next to the projection."""
    created = await create_task(services, git_repository)
    await start(services, created.spec.id)
    await RebuildTaskStateService(services).execute(created.spec.id)

    leftovers = [item.name for item in created.paths.root.iterdir() if item.name.endswith(".tmp")]

    assert leftovers == []


async def test_list_tasks_summarises_everything(two_agent_services, git_repository) -> None:
    services = two_agent_services
    first = await create_task(services, git_repository, title="Primera")
    await create_task(services, git_repository, title="Segunda")
    await start(services, first.spec.id)

    summaries = await ListTasksService(services).execute()

    assert len(summaries) == 2
    by_id = {item.task_id: item for item in summaries}
    assert by_id[first.spec.id].status is TaskStatus.ACTIVE
    assert by_id[first.spec.id].assignment_count == 1
    assert by_id[first.spec.id].last_event_type is EventType.ASSIGNMENT_STARTED
    assert all(not item.is_broken for item in summaries)


async def test_list_tasks_reports_a_corrupt_task_instead_of_hiding_it(
    services, git_repository
) -> None:
    healthy = await create_task(services, git_repository, title="Sana")
    broken = await create_task(services, git_repository, title="Rota")
    with broken.paths.events_file.open("a", encoding="utf-8") as handle:
        handle.write("not json at all\n")

    summaries = await ListTasksService(services).execute()
    by_id = {item.task_id: item for item in summaries}

    assert len(summaries) == 2
    assert not by_id[healthy.spec.id].is_broken
    assert by_id[broken.spec.id].is_broken
    assert "line 2" in (by_id[broken.spec.id].error or "")


async def test_show_task_assembles_the_full_view(services, git_repository) -> None:
    created = await create_task(services, git_repository)
    started = await start(services, created.spec.id)
    await CreateCheckpointService(services).execute(
        created.spec.id, started.assignment.assignment_id
    )

    view = await ShowTaskService(services).execute(created.spec.id)

    assert view.spec.id == created.spec.id
    assert view.state.status is TaskStatus.ACTIVE
    assert len(view.events) == 6
    assert view.latest_checkpoint is not None
    assert not view.cache_is_stale
    assert view.paths.task_file.is_file()


async def test_logs_filter_by_type_and_agent(two_agent_services, git_repository) -> None:
    services = two_agent_services
    created = await create_task(services, git_repository)
    started = await start(services, created.spec.id)
    await HandoffService(services).execute(
        created.spec.id,
        source_assignment_id=started.assignment.assignment_id,
        target_agent_id="codex",
    )

    reader = ReadEventsService(services)

    everything = await reader.execute(created.spec.id)
    assert len(everything) == 7

    checkpoints = await reader.execute(created.spec.id, event_type=EventType.CHECKPOINT_CREATED)
    assert len(checkpoints) == 1

    by_agent = await reader.execute(created.spec.id, agent_id="codex")
    assert [item.event_type for item in by_agent] == [EventType.HANDOFF_COMPLETED]

    limited = await reader.execute(created.spec.id, limit=2)
    assert [item.sequence for item in limited] == [6, 7]
