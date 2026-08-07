"""Phase 4 end to end, against real, temporary Git repositories.

generate -> revise -> approve -> prepare -> start -> complete -> unblock, with
the fake agent only. No real agent CLI is ever launched, and no plan is ever
materialised without an explicit approval.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from flowmarshal.agents.fake import FakeAgentAdapter
from flowmarshal.application.approve_plan import ApprovePlanService, RejectPlanService
from flowmarshal.application.complete_assignment import CompleteAssignmentService
from flowmarshal.application.create_task import CreateTaskService, NewTaskRequest
from flowmarshal.application.plan_authoring import (
    GeneratePlanService,
    ImportPlanService,
    RegeneratePlanService,
    RevisePlanService,
)
from flowmarshal.application.plan_queries import (
    ListAssignmentsService,
    ListPlansService,
    ShowPlanService,
    ValidatePlanService,
)
from flowmarshal.application.prepare_workspace import PrepareWorkspaceService
from flowmarshal.application.rebuild_state import RebuildTaskStateService
from flowmarshal.application.start_assignment import StartAssignmentService
from flowmarshal.domain.assignments import AssignmentStatus
from flowmarshal.domain.events import EventType
from flowmarshal.domain.plan_validation import PlanIssueCode
from flowmarshal.domain.plans import PlanStatus
from flowmarshal.domain.readiness import AssignmentReadiness
from flowmarshal.errors import (
    AgentCannotPlanError,
    AssignmentNotCompletableError,
    AssignmentNotReadyError,
    PlanArtifactError,
    PlanDigestMismatchError,
    PlanFrozenError,
    PlanningError,
    PlanNotApprovableError,
    PlanNotFoundError,
    PlanRevisionNotFoundError,
    StalePlanRevisionError,
)
from flowmarshal.storage.event_store import JsonlEventStore

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


@pytest.fixture
def services(services_factory, git_client):
    """Only ``fake`` can plan and be executed."""
    return services_factory(git_client)


@pytest.fixture
def two_agent_services(services_factory, git_client, fixed_clock):
    """``codex`` is impersonated by a second fake adapter, never the real CLI."""
    return services_factory(
        git_client,
        agents=[
            FakeAgentAdapter(clock=fixed_clock),
            FakeAgentAdapter(agent_id="codex", clock=fixed_clock),
        ],
    )


@pytest.fixture
async def project(git_repository: Path, verification_suite_file, run_git) -> Path:
    """A repository whose project declares a ``tests`` check, and commits it.

    Committed on purpose: the planning context only ever reads files git
    tracks, so an uncommitted suite would not be part of it.
    """
    verification_suite_file(git_repository, "tests")
    await run_git(git_repository, "add", ".flowmarshal/verification.yaml")
    await run_git(git_repository, "commit", "-m", "Add the verification suite")
    return git_repository


async def create_task(services, repository: Path, **overrides: object):
    return await CreateTaskService(services).execute(
        NewTaskRequest(
            title=overrides.pop("title", "Implementar gestion de devoluciones"),
            cwd=repository,
            acceptance_criteria=overrides.pop(
                "acceptance_criteria", ("La operacion se persiste", "Existen pruebas")
            ),
            **overrides,
        )
    )


async def generate(services, plans, task_id: str, **overrides: object):
    return await GeneratePlanService(services, plans).execute(
        task_id, coordinator=overrides.pop("coordinator", "fake"), **overrides
    )


async def event_types(services, task_id: str) -> list[EventType]:
    return [event.event_type for event in await services.read_events(task_id)]


# --------------------------------------------------------------------------- #
# Generating
# --------------------------------------------------------------------------- #


async def test_generating_a_plan_materialises_nothing(services, plan_repository, project) -> None:
    """A plan is a proposal: no assignment, no branch, no worktree, no process."""
    created = await create_task(services, project)

    recorded = await generate(services, plan_repository, created.spec.id)

    assert recorded.plan.status is PlanStatus.PROPOSED
    assert recorded.revision.revision == 1
    assert recorded.state.assignments == []
    assert recorded.state.workspaces == []
    assert await event_types(services, created.spec.id) == [
        EventType.TASK_CREATED,
        EventType.PLAN_PROPOSED,
    ]


async def test_the_artefact_is_written_and_its_digest_recorded(
    services, plan_repository, project
) -> None:
    created = await create_task(services, project)

    recorded = await generate(services, plan_repository, created.spec.id)

    assert recorded.stored.path.is_file()
    assert recorded.plan.latest is not None
    assert recorded.plan.latest.digest == recorded.stored.digest
    document = yaml.safe_load(recorded.stored.path.read_text(encoding="utf-8"))
    assert document["plan_id"] == recorded.plan.plan_id
    assert document["task_id"] == created.spec.id


async def test_a_generated_plan_for_a_configured_project_is_clean(
    services, plan_repository, project
) -> None:
    created = await create_task(services, project)

    recorded = await generate(services, plan_repository, created.spec.id)

    assert recorded.validation.is_clean, [issue.message for issue in recorded.validation.issues]


async def test_without_a_verification_suite_the_plan_is_only_warned_about(
    services, plan_repository, git_repository
) -> None:
    created = await create_task(services, git_repository)

    recorded = await generate(services, plan_repository, created.spec.id)

    assert not recorded.validation.has_errors
    assert PlanIssueCode.VERIFICATION_SUITE_MISSING in {
        issue.code for issue in recorded.validation.warnings
    }


async def test_an_agent_that_cannot_plan_is_refused(services, plan_repository, project) -> None:
    created = await create_task(services, project)

    with pytest.raises(AgentCannotPlanError, match="claude"):
        await generate(services, plan_repository, created.spec.id, coordinator="claude")


async def test_a_planner_that_fails_records_nothing(
    services_factory, git_client, fixed_clock, plan_repository, project
) -> None:
    services = services_factory(
        git_client, agent=FakeAgentAdapter(clock=fixed_clock, planning_failure="quota exhausted")
    )
    created = await create_task(services, project)

    with pytest.raises(PlanningError, match="quota"):
        await generate(services, plan_repository, created.spec.id)

    assert await event_types(services, created.spec.id) == [EventType.TASK_CREATED]


async def test_the_context_snapshot_records_what_the_planner_saw(
    services, plan_repository, project
) -> None:
    created = await create_task(services, project)
    recorded = await generate(services, plan_repository, created.spec.id)

    snapshot = await plan_repository.read_context(created.spec.id, recorded.plan_id, 1)

    assert snapshot is not None
    assert snapshot.base_commit == created.spec.repository.base_commit
    assert snapshot.tracked_file_count >= 1
    assert ".flowmarshal/verification.yaml" in snapshot.included_files
    assert snapshot.limits["max_total_bytes"] > 0


# --------------------------------------------------------------------------- #
# Importing
# --------------------------------------------------------------------------- #


async def test_importing_a_plan_is_still_only_a_proposal(
    services, plan_repository, project, plan_fixture
) -> None:
    created = await create_task(services, project)
    path = plan_fixture("valid-hybrid.yaml", created.spec.id)

    recorded = await ImportPlanService(services, plan_repository).execute(created.spec.id, path)

    assert recorded.plan.status is PlanStatus.PROPOSED
    assert not recorded.validation.has_errors
    assert recorded.validation.warnings == ()
    assert recorded.state.assignments == []
    assert [item.key for item in recorded.revision.assignments] == ["api", "web", "docs"]
    # Reading what another assignment writes is worth saying, and nothing more.
    assert {item.code for item in recorded.validation.infos} == {
        PlanIssueCode.PATH_WRITE_OVER_READ_ONLY
    }


async def test_an_imported_plan_never_keeps_the_plan_id_from_the_file(
    services, plan_repository, project, plan_fixture
) -> None:
    """Trusting an id from a file would let one import overwrite another plan."""
    created = await create_task(services, project)
    path = plan_fixture("valid-hybrid.yaml", created.spec.id)
    path.write_text(
        path.read_text(encoding="utf-8") + "\nplan_id: PLAN-SOMEONE-ELSE\n", encoding="utf-8"
    )

    recorded = await ImportPlanService(services, plan_repository).execute(created.spec.id, path)

    assert recorded.plan_id != "PLAN-SOMEONE-ELSE"
    assert recorded.plan_id.startswith("PLAN-")


async def test_a_malformed_plan_file_is_refused_before_anything_is_written(
    services, plan_repository, project, plan_fixture
) -> None:
    created = await create_task(services, project)
    path = plan_fixture("invalid-schema.yaml", created.spec.id)

    with pytest.raises(PlanArtifactError, match="not a valid plan"):
        await ImportPlanService(services, plan_repository).execute(created.spec.id, path)

    assert await event_types(services, created.spec.id) == [EventType.TASK_CREATED]


async def test_a_plan_written_for_another_task_is_refused(
    services, plan_repository, project, plan_fixture
) -> None:
    created = await create_task(services, project)
    path = plan_fixture("valid-hybrid.yaml", "FM-20260806-SOMEONELS")

    with pytest.raises(PlanArtifactError, match="belongs to one task"):
        await ImportPlanService(services, plan_repository).execute(created.spec.id, path)


async def test_a_file_that_is_not_yaml_at_all_is_refused(
    services, plan_repository, project, tmp_path
) -> None:
    created = await create_task(services, project)
    path = tmp_path / "plan.yaml"
    path.write_text("- just\n- a list\n", encoding="utf-8")

    with pytest.raises(PlanArtifactError, match="mapping"):
        await ImportPlanService(services, plan_repository).execute(created.spec.id, path)


async def test_a_plan_with_a_cycle_is_recorded_but_cannot_be_approved(
    services, plan_repository, project, plan_fixture
) -> None:
    """The revision is kept so the user can see and fix what was proposed."""
    created = await create_task(services, project)
    path = plan_fixture("invalid-cycle.yaml", created.spec.id)

    recorded = await ImportPlanService(services, plan_repository).execute(created.spec.id, path)

    assert PlanIssueCode.DEPENDENCY_CYCLE in {item.code for item in recorded.validation.errors}
    with pytest.raises(PlanNotApprovableError, match="never overridable"):
        await ApprovePlanService(services, plan_repository).execute(
            created.spec.id, recorded.plan_id, 1
        )


async def test_two_owners_of_the_same_tree_cannot_be_approved(
    services, plan_repository, project, plan_fixture
) -> None:
    created = await create_task(services, project)
    path = plan_fixture("invalid-owner-conflict.yaml", created.spec.id)

    recorded = await ImportPlanService(services, plan_repository).execute(created.spec.id, path)

    assert PlanIssueCode.PATH_OWNER_CONFLICT in {item.code for item in recorded.validation.errors}


async def test_an_uncertain_overlap_only_needs_the_warnings_accepted(
    services, plan_repository, project, plan_fixture
) -> None:
    created = await create_task(services, project)
    path = plan_fixture("warning-uncertain-overlap.yaml", created.spec.id)

    recorded = await ImportPlanService(services, plan_repository).execute(created.spec.id, path)

    assert not recorded.validation.has_errors
    assert PlanIssueCode.PATH_OVERLAP_UNCERTAIN in {
        item.code for item in recorded.validation.warnings
    }


# --------------------------------------------------------------------------- #
# Revisions
# --------------------------------------------------------------------------- #


async def test_revising_adds_a_revision_and_leaves_the_previous_one_byte_for_byte(
    services, plan_repository, project, plan_fixture
) -> None:
    created = await create_task(services, project)
    first = await generate(services, plan_repository, created.spec.id)
    original = first.stored.path.read_bytes()

    second = await RevisePlanService(services, plan_repository).execute(
        created.spec.id,
        first.plan_id,
        plan_fixture("valid-hybrid.yaml", created.spec.id),
        reason="Split the API from the client",
    )

    assert second.revision.revision == 2
    assert first.stored.path.read_bytes() == original
    assert second.stored.path != first.stored.path
    assert second.stored.digest != first.stored.digest
    assert [item.revision for item in second.plan.revisions] == [1, 2]
    assert second.plan.revisions[1].reason == "Split the API from the client"


async def test_regenerating_asks_the_planner_again_within_the_same_plan(
    services, plan_repository, project
) -> None:
    created = await create_task(services, project)
    first = await generate(services, plan_repository, created.spec.id)

    second = await RegeneratePlanService(services, plan_repository).execute(
        created.spec.id, first.plan_id, reason="Fresh look at the repository"
    )

    assert second.plan_id == first.plan_id
    assert second.revision.revision == 2
    assert await event_types(services, created.spec.id) == [
        EventType.TASK_CREATED,
        EventType.PLAN_PROPOSED,
        EventType.PLAN_REVISED,
    ]


async def test_a_revision_for_an_unknown_plan_is_refused(
    services, plan_repository, project, plan_fixture
) -> None:
    created = await create_task(services, project)

    with pytest.raises(PlanNotFoundError):
        await RevisePlanService(services, plan_repository).execute(
            created.spec.id,
            "PLAN-DOESNTEX",
            plan_fixture("valid-hybrid.yaml", created.spec.id),
            reason="No such plan",
        )


async def test_an_unrecorded_revision_is_rolled_back(
    services, plan_repository, project, monkeypatch
) -> None:
    """The artefact is written first, so a failed append must remove it again."""
    created = await create_task(services, project)
    first = await generate(services, plan_repository, created.spec.id)

    async def refuse(self, task_id: str, builder: object) -> None:
        raise OSError("the disk is full")

    monkeypatch.setattr(JsonlEventStore, "append", refuse)

    with pytest.raises(OSError, match="disk is full"):
        await RegeneratePlanService(services, plan_repository).execute(
            created.spec.id, first.plan_id, reason="This will not be recorded"
        )

    monkeypatch.undo()
    assert not plan_repository.revision_path(created.spec.id, first.plan_id, 2).is_file()
    assert first.stored.path.is_file()
    state = await services.project(created.spec.id)
    assert state.plan(first.plan_id).latest_revision_number == 1


# --------------------------------------------------------------------------- #
# Approval
# --------------------------------------------------------------------------- #


async def approved_plan(services, plans, project, plan_fixture, *, task=None):
    created = task or await create_task(services, project)
    recorded = await ImportPlanService(services, plans).execute(
        created.spec.id, plan_fixture("valid-hybrid.yaml", created.spec.id)
    )
    approved = await ApprovePlanService(services, plans).execute(
        created.spec.id, recorded.plan_id, 1
    )
    return created, approved


async def test_approval_materialises_every_assignment_at_once(
    services, plan_repository, project, plan_fixture
) -> None:
    created, approved = await approved_plan(services, plan_repository, project, plan_fixture)

    assert approved.plan.status is PlanStatus.APPROVED
    assert approved.plan.approved_revision == 1
    assert len(approved.assignments) == 3
    assert {item.status for item in approved.assignments} == {AssignmentStatus.PENDING}
    assert all(item.is_planned for item in approved.assignments)
    # One event for the whole plan: there is no state where half of it exists.
    assert await event_types(services, created.spec.id) == [
        EventType.TASK_CREATED,
        EventType.PLAN_PROPOSED,
        EventType.PLAN_APPROVED,
    ]


async def test_approval_translates_planned_keys_into_real_identifiers(
    services, plan_repository, project, plan_fixture
) -> None:
    _, approved = await approved_plan(services, plan_repository, project, plan_fixture)

    by_key = {item.plan_assignment_key: item for item in approved.assignments}
    docs = by_key["docs"]

    assert sorted(docs.depends_on) == sorted(
        [by_key["api"].assignment_id, by_key["web"].assignment_id]
    )
    assert all(item.startswith("ASG-") for item in docs.depends_on)
    assert by_key["api"].acceptance_criteria == ["AC-001"]
    assert by_key["api"].verification_checks == ["tests"]
    assert [item.pattern for item in by_key["web"].path_claims] == ["src/web/**"]


async def test_approval_creates_no_branch_and_no_worktree(
    services, plan_repository, project, plan_fixture
) -> None:
    _, approved = await approved_plan(services, plan_repository, project, plan_fixture)

    assert approved.state.workspaces == []
    assert all(item.workspace_id is None for item in approved.assignments)


async def test_the_preview_says_what_would_happen_without_doing_it(
    services, plan_repository, project, plan_fixture
) -> None:
    created = await create_task(services, project)
    recorded = await ImportPlanService(services, plan_repository).execute(
        created.spec.id, plan_fixture("valid-hybrid.yaml", created.spec.id)
    )

    preview = await ApprovePlanService(services, plan_repository).preview(
        created.spec.id, recorded.plan_id, 1
    )

    assert preview.assignment_count == 3
    assert preview.agents == ("fake",)
    assert preview.graph.levels == (("api", "web"), ("docs",))
    assert preview.digest == recorded.stored.digest
    state = await services.project(created.spec.id)
    assert state.assignments == []
    assert state.plan(recorded.plan_id).status is PlanStatus.PROPOSED


async def test_only_the_latest_revision_may_be_approved(
    services, plan_repository, project, plan_fixture
) -> None:
    """Approving an older revision would approve something nobody re-read."""
    created = await create_task(services, project)
    first = await generate(services, plan_repository, created.spec.id)
    await RevisePlanService(services, plan_repository).execute(
        created.spec.id,
        first.plan_id,
        plan_fixture("valid-hybrid.yaml", created.spec.id),
        reason="Better split",
    )

    with pytest.raises(StalePlanRevisionError, match="revision 2"):
        await ApprovePlanService(services, plan_repository).execute(
            created.spec.id, first.plan_id, 1
        )


async def test_approving_a_revision_that_does_not_exist_is_refused(
    services, plan_repository, project
) -> None:
    created = await create_task(services, project)
    recorded = await generate(services, plan_repository, created.spec.id)

    with pytest.raises(PlanRevisionNotFoundError):
        await ApprovePlanService(services, plan_repository).execute(
            created.spec.id, recorded.plan_id, 4
        )


async def test_an_edited_artefact_cannot_be_approved(services, plan_repository, project) -> None:
    created = await create_task(services, project)
    recorded = await generate(services, plan_repository, created.spec.id)
    recorded.stored.path.write_text(
        recorded.stored.path.read_text(encoding="utf-8").replace("fake", "codex"),
        encoding="utf-8",
    )

    with pytest.raises(PlanDigestMismatchError):
        await ApprovePlanService(services, plan_repository).execute(
            created.spec.id, recorded.plan_id, 1
        )


async def test_warnings_must_be_accepted_explicitly(
    services, plan_repository, git_repository
) -> None:
    created = await create_task(services, git_repository)
    recorded = await generate(services, plan_repository, created.spec.id)
    service = ApprovePlanService(services, plan_repository)

    with pytest.raises(PlanNotApprovableError, match="--accept-warnings"):
        await service.execute(created.spec.id, recorded.plan_id, 1)

    approved = await service.execute(created.spec.id, recorded.plan_id, 1, accept_warnings=True)

    assert approved.accepted_warnings >= 1
    assert len(approved.assignments) == 1


async def test_a_plan_can_only_be_approved_once(
    services, plan_repository, project, plan_fixture
) -> None:
    created, approved = await approved_plan(services, plan_repository, project, plan_fixture)

    with pytest.raises(PlanFrozenError, match="APPROVED"):
        await ApprovePlanService(services, plan_repository).execute(
            created.spec.id, approved.plan.plan_id, 1
        )


async def test_an_approved_plan_accepts_no_further_revision(
    services, plan_repository, project, plan_fixture
) -> None:
    created, approved = await approved_plan(services, plan_repository, project, plan_fixture)

    with pytest.raises(PlanFrozenError):
        await RevisePlanService(services, plan_repository).execute(
            created.spec.id,
            approved.plan.plan_id,
            plan_fixture("valid-hybrid.yaml", created.spec.id),
            reason="Too late",
        )


# --------------------------------------------------------------------------- #
# Rejection
# --------------------------------------------------------------------------- #


async def test_rejecting_keeps_every_artefact(services, plan_repository, project) -> None:
    created = await create_task(services, project)
    recorded = await generate(services, plan_repository, created.spec.id)

    rejected = await RejectPlanService(services, plan_repository).execute(
        created.spec.id, recorded.plan_id, reason="Prefiero dividir por capas"
    )

    assert rejected.status is PlanStatus.REJECTED
    assert rejected.rejected_revision == 1
    assert rejected.rejection_reason == "Prefiero dividir por capas"
    assert recorded.stored.path.is_file()
    state = await services.project(created.spec.id)
    assert state.assignments == []


async def test_a_rejected_plan_is_frozen(services, plan_repository, project) -> None:
    created = await create_task(services, project)
    recorded = await generate(services, plan_repository, created.spec.id)
    await RejectPlanService(services, plan_repository).execute(
        created.spec.id, recorded.plan_id, reason="No"
    )

    with pytest.raises(PlanFrozenError, match="REJECTED"):
        await ApprovePlanService(services, plan_repository).execute(
            created.spec.id, recorded.plan_id, 1
        )


# --------------------------------------------------------------------------- #
# Queries
# --------------------------------------------------------------------------- #


async def test_listing_and_showing_a_plan(services, plan_repository, project, plan_fixture) -> None:
    created = await create_task(services, project)
    recorded = await ImportPlanService(services, plan_repository).execute(
        created.spec.id, plan_fixture("valid-hybrid.yaml", created.spec.id)
    )

    summaries = await ListPlansService(services).execute(created.spec.id)
    view = await ShowPlanService(services, plan_repository).execute(
        created.spec.id, recorded.plan_id
    )

    assert [item.plan.plan_id for item in summaries] == [recorded.plan_id]
    assert summaries[0].error_count == 0
    assert view.revision.revision == 1
    assert view.graph.levels == (("api", "web"), ("docs",))
    assert view.acceptance_criteria == (
        ("AC-001", "La operacion se persiste"),
        ("AC-002", "Existen pruebas"),
    )
    assert view.context is not None


async def test_validating_reports_the_revision_as_it_stands_on_disk(
    services, plan_repository, project, plan_fixture
) -> None:
    created = await create_task(services, project)
    recorded = await ImportPlanService(services, plan_repository).execute(
        created.spec.id, plan_fixture("invalid-unknown-dependency.yaml", created.spec.id)
    )

    view = await ValidatePlanService(services, plan_repository).execute(
        created.spec.id, recorded.plan_id
    )

    codes = {issue.code for issue in view.validation.errors}
    assert PlanIssueCode.DEPENDENCY_NOT_FOUND in codes
    assert PlanIssueCode.VERIFICATION_CHECK_NOT_FOUND in codes


# --------------------------------------------------------------------------- #
# From approval to work
# --------------------------------------------------------------------------- #


async def test_a_dependent_assignment_may_not_start_before_its_dependency(
    services, plan_repository, project, plan_fixture
) -> None:
    created, approved = await approved_plan(services, plan_repository, project, plan_fixture)
    by_key = {item.plan_assignment_key: item for item in approved.assignments}
    docs = by_key["docs"].assignment_id

    # A workspace may be prepared in advance; starting the agent may not.
    await PrepareWorkspaceService(services, paths=services.workspace_paths).execute(
        created.spec.id, assignment_id=docs
    )

    with pytest.raises(AssignmentNotReadyError) as error:
        await StartAssignmentService(services).start_existing(created.spec.id, docs)

    assert by_key["api"].assignment_id in str(error.value)


async def test_completing_a_dependency_unblocks_what_waited_on_it(
    services, plan_repository, project, plan_fixture
) -> None:
    created, approved = await approved_plan(services, plan_repository, project, plan_fixture)
    by_key = {item.plan_assignment_key: item for item in approved.assignments}
    task_id = created.spec.id

    for key in ("api", "web"):
        assignment_id = by_key[key].assignment_id
        await PrepareWorkspaceService(services, paths=services.workspace_paths).execute(
            task_id, assignment_id=assignment_id
        )
        await StartAssignmentService(services).start_existing(task_id, assignment_id)

    first = await CompleteAssignmentService(services).execute(
        task_id, by_key["api"].assignment_id, summary="Endpoint listo"
    )
    second = await CompleteAssignmentService(services).execute(
        task_id, by_key["web"].assignment_id, summary="Pantalla lista"
    )

    assert first.unblocked == ()
    assert second.unblocked == (by_key["docs"].assignment_id,)

    views = {
        view.assignment.plan_assignment_key: view
        for view in await ListAssignmentsService(services).execute(task_id)
    }
    assert views["api"].readiness.readiness is AssignmentReadiness.TERMINAL
    assert views["docs"].readiness.readiness is AssignmentReadiness.NOT_PREPARED


async def test_completion_is_limited_to_the_fake_agent(
    two_agent_services, plan_repository, project, plan_fixture
) -> None:
    """A real agent is judged by verification, never by an assertion."""
    services = two_agent_services
    created = await create_task(services, project)
    path = plan_fixture("valid-hybrid.yaml", created.spec.id)
    path.write_text(
        path.read_text(encoding="utf-8")
        .replace("candidate_agents:\n  - fake", "candidate_agents:\n  - fake\n  - codex")
        .replace("    agent: fake\n    role: frontend", "    agent: codex\n    role: frontend"),
        encoding="utf-8",
    )
    recorded = await ImportPlanService(services, plan_repository).execute(created.spec.id, path)
    approved = await ApprovePlanService(services, plan_repository).execute(
        created.spec.id, recorded.plan_id, 1, accept_warnings=True
    )

    web = next(item for item in approved.assignments if item.plan_assignment_key == "web")
    await PrepareWorkspaceService(services, paths=services.workspace_paths).execute(
        created.spec.id, assignment_id=web.assignment_id
    )
    await StartAssignmentService(services).start_existing(created.spec.id, web.assignment_id)

    with pytest.raises(AssignmentNotCompletableError, match="phase 5"):
        await CompleteAssignmentService(services).execute(
            created.spec.id, web.assignment_id, summary="Hecho"
        )


async def test_only_a_running_assignment_can_be_completed(
    services, plan_repository, project, plan_fixture
) -> None:
    created, approved = await approved_plan(services, plan_repository, project, plan_fixture)
    pending = approved.assignments[0].assignment_id

    with pytest.raises(AssignmentNotCompletableError, match="PENDING"):
        await CompleteAssignmentService(services).execute(
            created.spec.id, pending, summary="No empezo siquiera"
        )


async def test_completing_with_a_checkpoint_records_the_evidence(
    services, plan_repository, project, plan_fixture
) -> None:
    created, approved = await approved_plan(services, plan_repository, project, plan_fixture)
    api = next(item for item in approved.assignments if item.plan_assignment_key == "api")
    task_id = created.spec.id

    await PrepareWorkspaceService(services, paths=services.workspace_paths).execute(
        task_id, assignment_id=api.assignment_id
    )
    await StartAssignmentService(services).start_existing(task_id, api.assignment_id)

    completed = await CompleteAssignmentService(services).execute(
        task_id, api.assignment_id, summary="Endpoint listo", with_checkpoint=True
    )

    assert completed.checkpoint is not None
    assert completed.assignment.status is AssignmentStatus.COMPLETED
    assert completed.assignment.completion_summary == "Endpoint listo"
    assert EventType.ASSIGNMENT_COMPLETED in await event_types(services, task_id)


# --------------------------------------------------------------------------- #
# The projection is a cache
# --------------------------------------------------------------------------- #


async def test_the_whole_plan_survives_a_rebuild_from_the_log(
    services, plan_repository, project, plan_fixture
) -> None:
    created, approved = await approved_plan(services, plan_repository, project, plan_fixture)
    task_id = created.spec.id
    api = next(item for item in approved.assignments if item.plan_assignment_key == "api")

    await PrepareWorkspaceService(services, paths=services.workspace_paths).execute(
        task_id, assignment_id=api.assignment_id
    )
    await StartAssignmentService(services).start_existing(task_id, api.assignment_id)
    await CompleteAssignmentService(services).execute(
        task_id, api.assignment_id, summary="Endpoint listo"
    )

    before = await services.project(task_id)
    outcome = await RebuildTaskStateService(services).execute(task_id, check_only=True)
    rebuilt = await services.project(task_id)

    assert outcome.matches
    assert rebuilt == before
    assert rebuilt.plan(approved.plan.plan_id).status is PlanStatus.APPROVED
    assert len(rebuilt.assignments) == 3
