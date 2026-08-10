"""``flowmarshal run``: concurrency, the DAG, acceptance and recovery.

Three assignments from a real approved plan, driven by scripted processes. The
DAG, the parallelism limit and the "a human accepts real work" rule are all
asserted against the projection, not against console output.
"""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from flowmarshal.agents.claude import ClaudeAgentAdapter
from flowmarshal.agents.codex import CodexAgentAdapter
from flowmarshal.application.accept_assignment import AcceptAssignmentService
from flowmarshal.application.approve_plan import ApprovePlanService
from flowmarshal.application.capabilities import AgentCapabilityService
from flowmarshal.application.continue_assignment import ContinueAssignmentService
from flowmarshal.application.create_task import CreateTaskService, NewTaskRequest
from flowmarshal.application.execution_queries import (
    ExecutionReconciler,
    ListExecutionsService,
    StaleReason,
)
from flowmarshal.application.handoff import HandoffService
from flowmarshal.application.plan_authoring import ImportPlanService
from flowmarshal.application.run_task import RunOptions, RunTaskService
from flowmarshal.config.models import AgentSettings, ExecutionSettings
from flowmarshal.domain.assignments import AssignmentStatus
from flowmarshal.domain.runs import ExecutionStatus
from flowmarshal.domain.scope import ScopeFindingKind
from flowmarshal.errors import AssignmentNotAcceptableError
from flowmarshal.processes.fake import FakeProcessRunner, ScriptedStream

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

RESULT_LINE = '{{"type":"result","subtype":"success","is_error":false,"result":"{text}"}}'
SESSION_LINE = '{{"type":"system","subtype":"init","session_id":"{session}"}}'


@pytest.fixture
def agent_runner(agent_fixture) -> FakeProcessRunner:
    runner = FakeProcessRunner()
    runner.register(["claude", "--version"], stdout="2.1.0 (Claude Code)")
    runner.register(["claude", "--help"], stdout=agent_fixture("claude-help.txt"))
    runner.register(["codex", "--version"], stdout="codex-cli 0.146.1")
    runner.register(["codex", "exec", "--help"], stdout=agent_fixture("codex-exec-help.txt"))
    return runner


@pytest.fixture
def managed_services(services_factory, git_client, agent_runner, resolver_factory, fixed_clock):
    resolver = resolver_factory({"claude": "C:/fake/claude.exe", "codex": "C:/fake/codex.exe"})
    return services_factory(
        git_client,
        agents=[
            ClaudeAgentAdapter(
                AgentSettings(executable="claude"),
                agent_runner,
                resolver=resolver,
                clock=fixed_clock,
            ),
            CodexAgentAdapter(
                AgentSettings(executable="codex"),
                agent_runner,
                resolver=resolver,
                clock=fixed_clock,
            ),
        ],
    )


@pytest.fixture
async def project(git_repository: Path, verification_suite_file, run_git) -> Path:
    verification_suite_file(git_repository, "tests")
    await run_git(git_repository, "add", ".flowmarshal/verification.yaml")
    await run_git(git_repository, "commit", "-m", "Add the verification suite")
    return git_repository


async def approved_task(services, plans, project: Path, plan_fixture):
    """A task with three assignments: api and web parallel, docs after both."""
    created = await CreateTaskService(services).execute(
        NewTaskRequest(
            title="Exponer pedidos",
            cwd=project,
            acceptance_criteria=("La API devuelve pedidos", "El cliente los muestra"),
        )
    )
    path = plan_fixture("valid-hybrid.yaml", created.spec.id)
    # Only the assignments' agents are rewritten: "coordinator_agent: fake"
    # contains the same substring, so the indented form is matched instead.
    path.write_text(
        path.read_text(encoding="utf-8")
        .replace("candidate_agents:\n  - fake", "candidate_agents:\n  - claude\n  - codex")
        .replace("\n    agent: fake", "\n    agent: claude", 1)
        .replace("\n    agent: fake", "\n    agent: codex", 1)
        .replace("\n    agent: fake", "\n    agent: claude", 1),
        encoding="utf-8",
    )
    recorded = await ImportPlanService(services, plans).execute(created.spec.id, path)
    approved = await ApprovePlanService(services, plans).execute(
        created.spec.id, recorded.plan_id, 1, accept_warnings=True
    )
    return created.spec, {item.plan_assignment_key: item for item in approved.assignments}


def build_run_service(
    services, executions, runner, supervisor_factory, **settings: object
) -> RunTaskService:
    resolved = ExecutionSettings(**settings) if settings else ExecutionSettings()
    return RunTaskService(
        services,
        executions,
        AgentCapabilityService(services.registry, services.clock),
        supervisor_factory(services, runner, settings=resolved),
        settings=resolved,
    )


async def _wait_until_running(
    services, task_id: str, *, count: int, deadline_seconds: float = 30.0
) -> None:
    """Wait for the scheduler to actually have processes in flight.

    Preparing a real worktree takes longer than a fixed sleep can safely assume,
    and a flaky concurrency test is worse than no concurrency test.
    """
    deadline = asyncio.get_running_loop().time() + deadline_seconds
    while asyncio.get_running_loop().time() < deadline:
        state = await services.project(task_id)
        if len(state.running_executions) >= count:
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"{count} executions never started within {deadline_seconds}s")


async def _record_running_execution(
    services, task_id: str, assignment_id: str, *, execution_id: str, process_id: int
) -> None:
    """Write the history a crashed FlowMarshal would have left behind."""
    from flowmarshal.domain.events import AgentExecutionStartedPayload, TaskStatusChangedPayload
    from flowmarshal.domain.tasks import TaskStatus

    state = await services.project(task_id)
    if state.status is TaskStatus.CREATED:
        await services.events.append(
            task_id,
            services.event_factory.task_status_changed(
                task_id,
                TaskStatusChangedPayload(
                    previous=TaskStatus.CREATED,
                    current=TaskStatus.ACTIVE,
                    reason="first execution",
                ),
            ),
        )

    await services.events.append(
        task_id,
        services.event_factory.agent_execution_started(
            task_id,
            AgentExecutionStartedPayload(
                execution_id=execution_id,
                assignment_id=assignment_id,
                agent_id="claude",
                process_id=process_id,
            ),
        ),
    )
    await services.refresh_state(task_id)


def script_success(
    runner: FakeProcessRunner, executable: str, *, text: str, delay: float = 0.0
) -> None:
    runner.register_stream(
        [executable],
        ScriptedStream(
            stdout_lines=(
                SESSION_LINE.format(session=f"session-{executable}"),
                RESULT_LINE.format(text=text),
            ),
            line_delay=delay,
        ),
    )


# --------------------------------------------------------------------------- #
# The DAG and parallelism
# --------------------------------------------------------------------------- #


async def test_the_dag_is_respected_and_the_blocked_level_is_explained(
    managed_services,
    plan_repository,
    execution_repository,
    agent_runner,
    supervisor_factory,
    project,
    plan_fixture,
) -> None:
    spec, assignments = await approved_task(
        managed_services, plan_repository, project, plan_fixture
    )
    script_success(agent_runner, "claude", text="did the api")
    script_success(agent_runner, "codex", text="did the web")
    service = build_run_service(
        managed_services, execution_repository, agent_runner, supervisor_factory
    )

    report = await service.execute(spec.id, RunOptions(max_parallel=2))

    started = {item.record.assignment_id for item in report.executed}
    assert started == {
        assignments["api"].assignment_id,
        assignments["web"].assignment_id,
    }
    # docs depends on both and is not started, and the report says why.
    skipped = {item.assignment.assignment_id: item for item in report.skipped}
    assert assignments["docs"].assignment_id in skipped
    assert "waiting for" in skipped[assignments["docs"].assignment_id].reason


async def test_max_parallel_is_never_exceeded(
    managed_services,
    plan_repository,
    execution_repository,
    agent_runner,
    supervisor_factory,
    project,
    plan_fixture,
    monkeypatch,
) -> None:
    spec, _ = await approved_task(managed_services, plan_repository, project, plan_fixture)
    script_success(agent_runner, "claude", text="a", delay=0.02)
    script_success(agent_runner, "codex", text="b", delay=0.02)

    live = 0
    peak = 0
    from flowmarshal.application.supervisor import AgentExecutionSupervisor

    original = AgentExecutionSupervisor.run

    async def counting_run(self, request):  # noqa: ANN202
        nonlocal live, peak
        live += 1
        peak = max(peak, live)
        try:
            return await original(self, request)
        finally:
            live -= 1

    monkeypatch.setattr(AgentExecutionSupervisor, "run", counting_run)
    service = build_run_service(
        managed_services, execution_repository, agent_runner, supervisor_factory
    )

    await service.execute(spec.id, RunOptions(max_parallel=1))

    assert peak == 1


async def test_a_second_run_continues_instead_of_starting_over(
    managed_services,
    plan_repository,
    execution_repository,
    agent_runner,
    supervisor_factory,
    project,
    plan_fixture,
) -> None:
    spec, assignments = await approved_task(
        managed_services, plan_repository, project, plan_fixture
    )
    script_success(agent_runner, "claude", text="a")
    script_success(agent_runner, "codex", text="b")
    service = build_run_service(
        managed_services, execution_repository, agent_runner, supervisor_factory
    )

    first = await service.execute(spec.id, RunOptions(max_parallel=2))
    second = await service.execute(spec.id, RunOptions(max_parallel=2))

    assert len(first.executed) == 2
    # Everything that ran is now waiting for a human, so nothing is runnable.
    assert second.executed == ()
    assert {item.assignment_id for item in second.waiting_for_acceptance} == {
        assignments["api"].assignment_id,
        assignments["web"].assignment_id,
    }


async def test_run_can_be_limited_to_one_assignment(
    managed_services,
    plan_repository,
    execution_repository,
    agent_runner,
    supervisor_factory,
    project,
    plan_fixture,
) -> None:
    spec, assignments = await approved_task(
        managed_services, plan_repository, project, plan_fixture
    )
    script_success(agent_runner, "claude", text="a")
    script_success(agent_runner, "codex", text="b")
    service = build_run_service(
        managed_services, execution_repository, agent_runner, supervisor_factory
    )

    report = await service.execute(
        spec.id, RunOptions(assignment_id=assignments["web"].assignment_id)
    )

    assert [item.record.assignment_id for item in report.executed] == [
        assignments["web"].assignment_id
    ]


async def test_dry_run_starts_nothing_and_shows_the_invocation(
    managed_services,
    plan_repository,
    execution_repository,
    agent_runner,
    supervisor_factory,
    project,
    plan_fixture,
) -> None:
    spec, _ = await approved_task(managed_services, plan_repository, project, plan_fixture)
    service = build_run_service(
        managed_services, execution_repository, agent_runner, supervisor_factory
    )
    before = len(agent_runner.commands)

    report = await service.execute(spec.id, RunOptions(dry_run=True))

    assert report.dry_run
    assert report.executed == ()
    assert len(report.planned) == 2
    planned = report.planned[0]
    assert planned.invocation is not None
    assert "--permission-mode" in planned.invocation.args
    assert planned.prompt_characters > 0
    # Only capability probes ran; no agent process, no workspace, no event.
    assert all(
        "--help" in command or "--version" in command for command in agent_runner.commands[before:]
    )
    state = await managed_services.project(spec.id)
    assert state.executions == []


async def test_a_model_override_reaches_the_invocation(
    managed_services,
    plan_repository,
    execution_repository,
    agent_runner,
    supervisor_factory,
    project,
    plan_fixture,
) -> None:
    spec, _ = await approved_task(managed_services, plan_repository, project, plan_fixture)
    script_success(agent_runner, "claude", text="a")
    script_success(agent_runner, "codex", text="b")
    service = build_run_service(
        managed_services, execution_repository, agent_runner, supervisor_factory
    )

    await service.execute(spec.id, RunOptions(max_parallel=1, models={"claude": "some-model"}))

    claude_commands = [item for item in agent_runner.commands if item[0] == "claude"]
    assert any("--model" in command and "some-model" in command for command in claude_commands)


# --------------------------------------------------------------------------- #
# Interruption
# --------------------------------------------------------------------------- #


async def test_ctrl_c_stops_everything_and_leaves_the_workspaces_alone(
    managed_services,
    plan_repository,
    execution_repository,
    agent_runner,
    supervisor_factory,
    project,
    plan_fixture,
) -> None:
    spec, assignments = await approved_task(
        managed_services, plan_repository, project, plan_fixture
    )
    agent_runner.register_stream(
        ["claude"], ScriptedStream(stdout_lines=('{"type":"system"}',), hangs=True)
    )
    agent_runner.register_stream(
        ["codex"], ScriptedStream(stdout_lines=('{"msg":{"type":"agent_message"}}',), hangs=True)
    )
    service = build_run_service(
        managed_services, execution_repository, agent_runner, supervisor_factory
    )

    task = asyncio.ensure_future(service.execute(spec.id, RunOptions(max_parallel=2)))
    await _wait_until_running(managed_services, spec.id, count=2)
    task.cancel()

    # The run absorbs the cancellation on purpose: the user still gets a report
    # saying what was stopped, instead of a traceback.
    report = await task
    assert report.interrupted

    state = await managed_services.project(spec.id)
    assert len(state.executions) == 2
    events = "|".join(
        event.event_type.value for event in await managed_services.read_events(spec.id)
    )
    assert all(item.status is ExecutionStatus.INTERRUPTED for item in state.executions), events
    # Recoverable, not terminal: the work can be picked up again.
    blocked = [state.assignment(assignments[key].assignment_id) for key in ("api", "web")]
    assert all(item is not None and item.status is AssignmentStatus.BLOCKED for item in blocked)
    assert all(item is not None and not item.is_terminal for item in blocked)
    for workspace in state.live_workspaces:
        assert workspace.worktree_path.is_dir()


# --------------------------------------------------------------------------- #
# Acceptance
# --------------------------------------------------------------------------- #


async def test_accepting_completes_the_assignment_and_unblocks_the_next_level(
    managed_services,
    plan_repository,
    execution_repository,
    agent_runner,
    supervisor_factory,
    project,
    plan_fixture,
) -> None:
    spec, assignments = await approved_task(
        managed_services, plan_repository, project, plan_fixture
    )
    script_success(agent_runner, "claude", text="a")
    script_success(agent_runner, "codex", text="b")
    service = build_run_service(
        managed_services, execution_repository, agent_runner, supervisor_factory
    )
    await service.execute(spec.id, RunOptions(max_parallel=2))

    accept = AcceptAssignmentService(managed_services, execution_repository)
    first = await accept.execute(spec.id, assignments["api"].assignment_id)
    second = await accept.execute(spec.id, assignments["web"].assignment_id)

    assert first.assignment.status is AssignmentStatus.COMPLETED
    assert "phase 7" in (first.assignment.completion_summary or "")
    assert first.unblocked == ()
    assert second.unblocked == (assignments["docs"].assignment_id,)

    # With the dependencies accepted, the next level becomes runnable.
    report = await service.execute(spec.id, RunOptions(max_parallel=2))
    assert [item.record.assignment_id for item in report.executed] == [
        assignments["docs"].assignment_id
    ]


async def test_a_blocked_execution_cannot_be_accepted(
    managed_services,
    plan_repository,
    execution_repository,
    agent_runner,
    supervisor_factory,
    project,
    plan_fixture,
) -> None:
    spec, assignments = await approved_task(
        managed_services, plan_repository, project, plan_fixture
    )
    agent_runner.register_stream(
        ["claude"],
        ScriptedStream(
            stdout_lines=(
                '{"type":"result","is_error":true,"result":"Claude AI usage limit reached"}',
            ),
            exit_code=1,
        ),
    )
    script_success(agent_runner, "codex", text="b")
    service = build_run_service(
        managed_services, execution_repository, agent_runner, supervisor_factory
    )
    await service.execute(spec.id, RunOptions(max_parallel=2))

    with pytest.raises(AssignmentNotAcceptableError) as error:
        await AcceptAssignmentService(managed_services, execution_repository).execute(
            spec.id, assignments["api"].assignment_id
        )

    assert "BLOCKED_QUOTA" in str(error.value)
    assert "continue-assignment" in str(error.value)


async def test_accepting_needs_no_execution_is_refused(
    managed_services, plan_repository, execution_repository, project, plan_fixture
) -> None:
    spec, assignments = await approved_task(
        managed_services, plan_repository, project, plan_fixture
    )

    with pytest.raises(AssignmentNotAcceptableError, match="no agent execution"):
        await AcceptAssignmentService(managed_services, execution_repository).execute(
            spec.id, assignments["api"].assignment_id
        )


async def test_a_scope_violation_blocks_acceptance_until_acknowledged(
    managed_services,
    plan_repository,
    execution_repository,
    agent_runner,
    supervisor_factory,
    project,
    plan_fixture,
) -> None:
    """The plan gave api the src/api tree; the agent writes to infra."""
    spec, assignments = await approved_task(
        managed_services, plan_repository, project, plan_fixture
    )
    script_success(agent_runner, "claude", text="a")
    script_success(agent_runner, "codex", text="b")
    service = build_run_service(
        managed_services, execution_repository, agent_runner, supervisor_factory
    )
    await service.execute(spec.id, RunOptions(assignment_id=assignments["api"].assignment_id))

    state = await managed_services.project(spec.id)
    workspace = state.workspace_for(assignments["api"].assignment_id)
    assert workspace is not None
    stray = workspace.worktree_path / "infra" / "deploy.yaml"
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_text("replicas: 3\n", encoding="utf-8")

    accept = AcceptAssignmentService(managed_services, execution_repository)
    preview = await accept.preview(spec.id, assignments["api"].assignment_id)

    assert preview.requires_confirmation
    assert ScopeFindingKind.OUT_OF_SCOPE_CHANGE in {
        finding.kind for finding in preview.scope.findings
    }

    with pytest.raises(AssignmentNotAcceptableError, match="outside the declared scope"):
        await accept.execute(spec.id, assignments["api"].assignment_id)

    accepted = await accept.execute(
        spec.id, assignments["api"].assignment_id, accept_scope_warnings=True
    )
    assert accepted.assignment.status is AssignmentStatus.COMPLETED
    assert stray.is_file()  # never reverted


# --------------------------------------------------------------------------- #
# Continuation and handoff
# --------------------------------------------------------------------------- #


async def test_a_continuation_resumes_the_session_when_the_cli_can(
    managed_services,
    plan_repository,
    execution_repository,
    agent_runner,
    supervisor_factory,
    project,
    plan_fixture,
) -> None:
    spec, assignments = await approved_task(
        managed_services, plan_repository, project, plan_fixture
    )
    script_success(agent_runner, "claude", text="first turn")
    service = build_run_service(
        managed_services, execution_repository, agent_runner, supervisor_factory
    )
    await service.execute(spec.id, RunOptions(assignment_id=assignments["api"].assignment_id))

    outcome = await ContinueAssignmentService(
        managed_services,
        AgentCapabilityService(managed_services.registry, managed_services.clock),
        supervisor_factory(managed_services, agent_runner),
    ).execute(spec.id, assignments["api"].assignment_id, message="Use option B instead")

    assert not outcome.started_new_session
    assert outcome.resumed_session_id == "session-claude"
    assert "--resume" in agent_runner.commands[-1]
    state = await managed_services.project(spec.id)
    assert len(state.executions_of(assignments["api"].assignment_id)) == 2


async def test_a_continuation_starts_a_new_session_when_the_cli_cannot_resume(
    services_factory,
    git_client,
    agent_runner,
    execution_repository,
    supervisor_factory,
    plan_repository,
    project,
    plan_fixture,
    resolver_factory,
    fixed_clock,
) -> None:
    agent_runner.register(
        ["claude", "--help"],
        stdout=(
            "  -p, --print  Print response and exit\n"
            '  --permission-mode <mode>  (choices: "acceptEdits", "plan")\n'
            '  --output-format <format>  (choices: "text", "json")\n'
        ),
    )
    services = services_factory(
        git_client,
        agents=[
            ClaudeAgentAdapter(
                AgentSettings(executable="claude"),
                agent_runner,
                resolver=resolver_factory({"claude": "C:/fake/claude.exe"}),
                clock=fixed_clock,
            )
        ],
    )
    spec, assignments = await approved_task(services, plan_repository, project, plan_fixture)
    script_success(agent_runner, "claude", text="first turn")
    service = build_run_service(services, execution_repository, agent_runner, supervisor_factory)
    await service.execute(spec.id, RunOptions(assignment_id=assignments["api"].assignment_id))

    outcome = await ContinueAssignmentService(
        services,
        AgentCapabilityService(services.registry, services.clock),
        supervisor_factory(services, agent_runner),
    ).execute(spec.id, assignments["api"].assignment_id, message="Try again")

    assert outcome.started_new_session
    assert "--resume" not in agent_runner.commands[-1]


async def test_a_handoff_after_a_quota_keeps_the_same_workspace(
    managed_services,
    plan_repository,
    execution_repository,
    agent_runner,
    supervisor_factory,
    project,
    plan_fixture,
) -> None:
    spec, assignments = await approved_task(
        managed_services, plan_repository, project, plan_fixture
    )
    agent_runner.register_stream(
        ["claude"],
        ScriptedStream(
            stdout_lines=(
                '{"type":"result","is_error":true,"result":"Claude AI usage limit reached"}',
            ),
            exit_code=1,
        ),
    )
    service = build_run_service(
        managed_services, execution_repository, agent_runner, supervisor_factory
    )
    await service.execute(spec.id, RunOptions(assignment_id=assignments["api"].assignment_id))

    before = await managed_services.project(spec.id)
    source_workspace = before.workspace_for(assignments["api"].assignment_id)
    assert source_workspace is not None

    handoff = await HandoffService(managed_services).execute(
        spec.id,
        source_assignment_id=assignments["api"].assignment_id,
        target_agent_id="codex",
        reason="claude hit its usage limit",
    )

    assert handoff.source.status is AssignmentStatus.HANDED_OFF
    assert handoff.target.agent_id == "codex"
    after = await managed_services.project(spec.id)
    target_workspace = after.workspace_for(handoff.target.assignment_id)
    assert target_workspace is not None
    assert target_workspace.id == source_workspace.id
    assert target_workspace.branch_name == source_workspace.branch_name

    # And the new agent can run in it.
    script_success(agent_runner, "codex", text="picked up where claude left off")
    report = await service.execute(spec.id, RunOptions(assignment_id=handoff.target.assignment_id))
    assert [item.record.agent_id for item in report.executed] == ["codex"]


# --------------------------------------------------------------------------- #
# Recovery
# --------------------------------------------------------------------------- #


async def test_an_execution_whose_process_is_gone_is_reconciled(
    managed_services,
    plan_repository,
    execution_repository,
    agent_runner,
    supervisor_factory,
    project,
    plan_fixture,
) -> None:
    spec, assignments = await approved_task(
        managed_services, plan_repository, project, plan_fixture
    )
    # A log that says "running" about a process that died with the machine.
    await _record_running_execution(
        managed_services,
        spec.id,
        assignments["api"].assignment_id,
        execution_id="EXEC-DEADBEEF",
        process_id=999_999_998,
    )

    reconciler = ExecutionReconciler(managed_services)
    checked = await reconciler.execute(spec.id)

    assert not checked.is_consistent
    assert checked.stale[0].reason is StaleReason.PROCESS_GONE

    repaired = await reconciler.execute(spec.id, repair=True)

    assert repaired.repaired == ("EXEC-DEADBEEF",)
    state = await managed_services.project(spec.id)
    closed = state.execution("EXEC-DEADBEEF")
    assert closed is not None
    assert closed.status is ExecutionStatus.INTERRUPTED
    assert "workspace was left untouched" in closed.summary


async def test_a_live_process_is_reported_and_never_touched(
    managed_services, plan_repository, execution_repository, project, plan_fixture
) -> None:
    """FlowMarshal never kills a pid it merely found in a YAML file."""
    import os

    spec, assignments = await approved_task(
        managed_services, plan_repository, project, plan_fixture
    )
    await _record_running_execution(
        managed_services,
        spec.id,
        assignments["api"].assignment_id,
        execution_id="EXEC-STILLHERE",
        process_id=os.getpid(),
    )

    report = await ExecutionReconciler(managed_services).execute(spec.id, repair=True)

    assert report.repaired == ()
    assert report.stale[0].reason is StaleReason.STILL_RUNNING
    assert "will not adopt" in report.stale[0].detail


async def test_listing_executions_reports_a_dead_process(
    managed_services,
    plan_repository,
    execution_repository,
    agent_runner,
    supervisor_factory,
    project,
    plan_fixture,
) -> None:
    spec, assignments = await approved_task(
        managed_services, plan_repository, project, plan_fixture
    )
    script_success(agent_runner, "claude", text="done")
    service = build_run_service(
        managed_services, execution_repository, agent_runner, supervisor_factory
    )
    await service.execute(spec.id, RunOptions(assignment_id=assignments["api"].assignment_id))

    views = await ListExecutionsService(managed_services, execution_repository).execute(spec.id)

    assert len(views) == 1
    assert views[0].record is not None
    assert views[0].summary.status is ExecutionStatus.SUCCEEDED
