"""Running a real adapter against a scripted process.

Everything here uses the production adapters, the production supervisor and the
production repositories. The only substitution is the operating system: no
``claude``, ``codex``, ``agent`` or ``agy`` is ever launched.
"""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from flowmarshal.agents.claude import ClaudeAgentAdapter
from flowmarshal.agents.codex import CodexAgentAdapter
from flowmarshal.application.create_task import CreateTaskService, NewTaskRequest
from flowmarshal.application.prepare_workspace import PrepareWorkspaceService
from flowmarshal.application.supervisor import ExecutionRequest
from flowmarshal.config.models import AgentSettings, ExecutionSettings
from flowmarshal.domain.assignments import AssignmentStatus
from flowmarshal.domain.events import EventType
from flowmarshal.domain.process import ProcessOutcome
from flowmarshal.domain.runs import ExecutionOutcome, ExecutionStatus, ExecutionTrigger
from flowmarshal.domain.scope import ScopeFindingKind
from flowmarshal.errors import AgentNotSafeForHeadlessError
from flowmarshal.processes.fake import FakeProcessRunner, ScriptedStream
from flowmarshal.storage.execution_repository import TRUNCATION_MARKER

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


@pytest.fixture
def agent_runner(agent_fixture) -> FakeProcessRunner:
    """A process runner that knows how to answer both CLIs' probes."""
    runner = FakeProcessRunner()
    runner.register(["claude", "--version"], stdout="2.1.0 (Claude Code)")
    runner.register(["claude", "--help"], stdout=agent_fixture("claude-help.txt"))
    runner.register(["codex", "--version"], stdout="codex-cli 0.146.1")
    runner.register(["codex", "exec", "--help"], stdout=agent_fixture("codex-exec-help.txt"))
    return runner


@pytest.fixture
def managed_services(services_factory, git_client, agent_runner, resolver_factory, fixed_clock):
    """Task services whose claude and codex adapters are installed and scripted."""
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


async def prepared_assignment(services, repository: Path, agent_id: str = "claude"):
    """A task with one assignment on ``agent_id``, its worktree ready."""
    created = await CreateTaskService(services).execute(
        NewTaskRequest(
            title="Exponer pedidos",
            cwd=repository,
            acceptance_criteria=("La API devuelve pedidos",),
        )
    )
    from flowmarshal.application.create_assignment import CreateAssignmentService

    assignment = await CreateAssignmentService(services).execute(created.spec.id, agent_id)
    prepared = await PrepareWorkspaceService(services, paths=services.workspace_paths).execute(
        created.spec.id, assignment_id=assignment.assignment_id
    )
    return created.spec, assignment, prepared.workspace


def request_for(spec, assignment, workspace, **overrides: object) -> ExecutionRequest:
    values = {
        "task_id": spec.id,
        "assignment_id": assignment.assignment_id,
        "agent_id": assignment.agent_id,
        "prompt": "Do the work described above.",
        "workspace_path": workspace.worktree_path,
        "workspace_id": workspace.id,
        "base_commit": workspace.base_commit,
    }
    values.update(overrides)
    return ExecutionRequest(**values)


# --------------------------------------------------------------------------- #
# A successful turn
# --------------------------------------------------------------------------- #


async def test_a_successful_execution_is_recorded_end_to_end(
    managed_services, agent_runner, supervisor_factory, git_repository, agent_lines
) -> None:
    spec, assignment, workspace = await prepared_assignment(managed_services, git_repository)
    agent_runner.register_stream(
        ["claude"], ScriptedStream(stdout_lines=tuple(agent_lines("claude-stream.jsonl")))
    )
    supervisor = supervisor_factory(managed_services, agent_runner)

    report = await supervisor.run(request_for(spec, assignment, workspace))

    record = report.record
    assert record.execution_id.startswith("EXEC-")
    assert record.status is ExecutionStatus.SUCCEEDED
    assert record.outcome is ExecutionOutcome.SUCCESS
    assert record.session is not None
    assert record.session.native_id == "11111111-2222-3333-4444-555555555555"
    assert record.summary == "Added the orders endpoint and its tests"
    assert record.event_count > 0
    assert record.process_id == 4242


async def test_a_clean_exit_leaves_the_assignment_waiting_for_a_human(
    managed_services, agent_runner, supervisor_factory, git_repository, agent_lines
) -> None:
    """The rule the whole phase turns on: exit 0 is not 'done' (ADR-0014)."""
    spec, assignment, workspace = await prepared_assignment(managed_services, git_repository)
    agent_runner.register_stream(
        ["claude"], ScriptedStream(stdout_lines=tuple(agent_lines("claude-stream.jsonl")))
    )
    supervisor = supervisor_factory(managed_services, agent_runner)

    report = await supervisor.run(request_for(spec, assignment, workspace))

    updated = report.state.assignment(assignment.assignment_id)
    assert updated is not None
    assert updated.status is AssignmentStatus.WAITING_FOR_USER
    assert updated.status is not AssignmentStatus.COMPLETED


async def test_the_task_log_records_lifecycle_and_the_run_directory_records_detail(
    managed_services,
    agent_runner,
    supervisor_factory,
    git_repository,
    agent_lines,
    execution_repository,
) -> None:
    spec, assignment, workspace = await prepared_assignment(managed_services, git_repository)
    agent_runner.register_stream(
        ["claude"], ScriptedStream(stdout_lines=tuple(agent_lines("claude-stream.jsonl")))
    )
    supervisor = supervisor_factory(managed_services, agent_runner)

    report = await supervisor.run(request_for(spec, assignment, workspace))

    types = [event.event_type for event in await managed_services.read_events(spec.id)]
    assert EventType.AGENT_EXECUTION_STARTED in types
    assert EventType.AGENT_EXECUTION_FINISHED in types
    # One line per token would make a task's history unreadable.
    assert types.count(EventType.AGENT_EXECUTION_FINISHED) == 1

    events = await execution_repository.read_stream(spec.id, report.record.execution_id, "events")
    assert len(events) > 3
    stdout = await execution_repository.read_stream(spec.id, report.record.execution_id, "stdout")
    assert stdout


async def test_the_prompt_goes_on_stdin_and_never_into_the_arguments(
    managed_services, agent_runner, supervisor_factory, git_repository
) -> None:
    spec, assignment, workspace = await prepared_assignment(managed_services, git_repository)
    agent_runner.register_stream(["claude"], ScriptedStream(stdout_lines=('{"type":"result"}',)))
    supervisor = supervisor_factory(managed_services, agent_runner)

    await supervisor.run(request_for(spec, assignment, workspace, prompt="UNIQUE-PROMPT-MARKER"))

    assert any(
        payload and "UNIQUE-PROMPT-MARKER" in payload for payload in agent_runner.stdin_payloads
    )
    assert all("UNIQUE-PROMPT-MARKER" not in " ".join(command) for command in agent_runner.commands)


# --------------------------------------------------------------------------- #
# Things that go wrong
# --------------------------------------------------------------------------- #


async def test_a_quota_blocks_the_assignment_and_suggests_a_handoff(
    managed_services, agent_runner, supervisor_factory, git_repository
) -> None:
    spec, assignment, workspace = await prepared_assignment(managed_services, git_repository)
    agent_runner.register_stream(
        ["claude"],
        ScriptedStream(
            stdout_lines=(
                '{"type":"result","subtype":"error","is_error":true,'
                '"result":"Claude AI usage limit reached. Try again later."}',
            ),
            exit_code=1,
        ),
    )
    supervisor = supervisor_factory(managed_services, agent_runner)

    report = await supervisor.run(request_for(spec, assignment, workspace))

    assert report.record.status is ExecutionStatus.BLOCKED_QUOTA
    updated = report.state.assignment(assignment.assignment_id)
    assert updated is not None
    assert updated.status is AssignmentStatus.BLOCKED_QUOTA

    summary = report.state.execution(report.record.execution_id)
    assert summary is not None
    assert "flowmarshal handoff" in summary.suggested_command


async def test_a_timeout_is_recorded_without_losing_the_output(
    managed_services, agent_runner, supervisor_factory, git_repository
) -> None:
    spec, assignment, workspace = await prepared_assignment(managed_services, git_repository)
    agent_runner.register_stream(
        ["claude"],
        ScriptedStream(
            stdout_lines=(
                '{"type":"assistant","message":{"content":[{"type":"text","text":"working"}]}}',
            ),
            outcome=ProcessOutcome.TIMED_OUT,
        ),
    )
    supervisor = supervisor_factory(managed_services, agent_runner)

    report = await supervisor.run(request_for(spec, assignment, workspace))

    assert report.record.status is ExecutionStatus.TIMED_OUT
    assert report.record.outcome is ExecutionOutcome.TIMEOUT
    updated = report.state.assignment(assignment.assignment_id)
    assert updated is not None
    assert updated.status is AssignmentStatus.BLOCKED


async def test_cancelling_records_the_execution_before_propagating(
    managed_services, agent_runner, supervisor_factory, git_repository
) -> None:
    """Ctrl+C must not lose the fact that a process ran."""
    spec, assignment, workspace = await prepared_assignment(managed_services, git_repository)
    agent_runner.register_stream(
        ["claude"], ScriptedStream(stdout_lines=('{"type":"system"}',), hangs=True)
    )
    supervisor = supervisor_factory(managed_services, agent_runner)

    task = asyncio.ensure_future(supervisor.run(request_for(spec, assignment, workspace)))
    await asyncio.sleep(0.05)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    state = await managed_services.project(spec.id)
    assert len(state.executions) == 1
    assert state.executions[0].status is ExecutionStatus.INTERRUPTED
    assignment_now = state.assignment(assignment.assignment_id)
    assert assignment_now is not None
    assert assignment_now.status is AssignmentStatus.BLOCKED


async def test_an_agent_that_cannot_be_run_headlessly_is_refused_before_launching(
    services_factory,
    git_client,
    agent_runner,
    supervisor_factory,
    git_repository,
    resolver_factory,
    fixed_clock,
) -> None:
    from flowmarshal.agents.cursor import CursorAgentAdapter

    agent_runner.register(["agent", "--version"], stdout="1.0")
    agent_runner.register(
        ["agent", "--help"], stdout="  -p, --print  Print output\n  --force  Skip approvals\n"
    )
    services = services_factory(
        git_client,
        agents=[
            CursorAgentAdapter(
                AgentSettings(executable="agent"),
                agent_runner,
                resolver=resolver_factory({"agent": "C:/fake/agent.exe"}),
                clock=fixed_clock,
            )
        ],
    )
    spec, assignment, workspace = await prepared_assignment(services, git_repository, "cursor")
    supervisor = supervisor_factory(services, agent_runner)

    with pytest.raises(AgentNotSafeForHeadlessError):
        await supervisor.run(request_for(spec, assignment, workspace))

    state = await services.project(spec.id)
    assert state.executions == []


# --------------------------------------------------------------------------- #
# Logs
# --------------------------------------------------------------------------- #


async def test_a_runaway_stream_is_truncated_with_a_marker(
    managed_services, agent_runner, supervisor_factory, git_repository, execution_repository
) -> None:
    spec, assignment, workspace = await prepared_assignment(managed_services, git_repository)
    agent_runner.register_stream(
        ["claude"],
        ScriptedStream(stdout_lines=tuple(f"line {index} " + "x" * 200 for index in range(500))),
    )
    supervisor = supervisor_factory(
        managed_services, agent_runner, settings=ExecutionSettings(log_max_bytes=64 * 1024)
    )

    report = await supervisor.run(request_for(spec, assignment, workspace))

    assert report.record.stdout_truncated
    lines = await execution_repository.read_stream(spec.id, report.record.execution_id, "stdout")
    assert any("FlowMarshal truncated" in line for line in lines)
    assert TRUNCATION_MARKER.format(limit=64 * 1024) in lines[-1]


async def test_a_known_secret_shape_is_redacted_from_the_logs(
    managed_services, agent_runner, supervisor_factory, git_repository, execution_repository
) -> None:
    spec, assignment, workspace = await prepared_assignment(managed_services, git_repository)
    agent_runner.register_stream(
        ["claude"],
        ScriptedStream(stdout_lines=("using sk-abcdefghijklmnopqrstuvwxyz0123456789",)),
    )
    supervisor = supervisor_factory(managed_services, agent_runner)

    report = await supervisor.run(request_for(spec, assignment, workspace))

    lines = await execution_repository.read_stream(spec.id, report.record.execution_id, "stdout")
    assert "[REDACTED]" in lines[0]
    assert "sk-abcdefghijkl" not in lines[0]


# --------------------------------------------------------------------------- #
# Several executions per assignment
# --------------------------------------------------------------------------- #


async def test_an_assignment_can_have_several_executions(
    managed_services, agent_runner, supervisor_factory, git_repository
) -> None:
    spec, assignment, workspace = await prepared_assignment(managed_services, git_repository)
    agent_runner.register_stream(
        ["claude"],
        ScriptedStream(
            stdout_lines=(
                '{"type":"system","subtype":"init","session_id":"session-one"}',
                '{"type":"result","subtype":"success","result":"first turn"}',
            )
        ),
    )
    supervisor = supervisor_factory(managed_services, agent_runner)

    first = await supervisor.run(request_for(spec, assignment, workspace))
    second = await supervisor.run(
        request_for(spec, assignment, workspace, trigger=ExecutionTrigger.CONTINUE)
    )

    assert first.record.execution_id != second.record.execution_id
    state = await managed_services.project(spec.id)
    assert len(state.executions_of(assignment.assignment_id)) == 2
    assert state.last_session_for(assignment.assignment_id) == "session-one"


async def test_resuming_passes_the_session_the_cli_itself_printed(
    managed_services, agent_runner, supervisor_factory, git_repository
) -> None:
    spec, assignment, workspace = await prepared_assignment(managed_services, git_repository)
    agent_runner.register_stream(
        ["claude"],
        ScriptedStream(
            stdout_lines=('{"type":"system","subtype":"init","session_id":"session-one"}',)
        ),
    )
    supervisor = supervisor_factory(managed_services, agent_runner)
    await supervisor.run(request_for(spec, assignment, workspace))

    await supervisor.run(
        request_for(
            spec,
            assignment,
            workspace,
            trigger=ExecutionTrigger.CONTINUE,
            resume_session_id="session-one",
        )
    )

    last = agent_runner.commands[-1]
    assert "--resume" in last
    assert "session-one" in last


# --------------------------------------------------------------------------- #
# Scope checking
# --------------------------------------------------------------------------- #


async def test_an_assignment_without_claims_yields_an_honest_uncertainty(
    managed_services, agent_runner, supervisor_factory, git_repository
) -> None:
    """A manually created assignment declared no scope, so nothing is concluded."""
    spec, assignment, workspace = await prepared_assignment(managed_services, git_repository)
    agent_runner.register_stream(["claude"], ScriptedStream(stdout_lines=('{"type":"result"}',)))

    stray = workspace.worktree_path / "infra" / "deploy.yaml"
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_text("replicas: 3\n", encoding="utf-8")

    supervisor = supervisor_factory(managed_services, agent_runner)
    report = await supervisor.run(request_for(spec, assignment, workspace))

    assert report.scope is not None
    assert report.scope.checked_paths >= 1
    assert {finding.kind for finding in report.scope.findings} == {
        ScopeFindingKind.OVERLAP_UNCERTAIN
    }
    assert stray.is_file()  # nothing was reverted


async def test_a_commit_the_agent_made_is_reported(
    managed_services, agent_runner, supervisor_factory, git_repository, run_git
) -> None:
    """FlowMarshal owns the branch lifecycle; it reports and never rewrites."""
    spec, assignment, workspace = await prepared_assignment(managed_services, git_repository)
    agent_runner.register_stream(["claude"], ScriptedStream(stdout_lines=('{"type":"result"}',)))

    rogue = workspace.worktree_path / "src" / "api.py"
    rogue.parent.mkdir(parents=True, exist_ok=True)
    rogue.write_text("print('hi')\n", encoding="utf-8")
    await run_git(workspace.worktree_path, "add", "-A")
    await run_git(workspace.worktree_path, "commit", "-m", "agent committed by itself")

    supervisor = supervisor_factory(managed_services, agent_runner)
    report = await supervisor.run(request_for(spec, assignment, workspace))

    assert report.scope is not None
    assert report.scope.unexpected_commits
    assert "agent committed by itself" in report.scope.unexpected_commits[0]
    assert report.scope.requires_confirmation


# --------------------------------------------------------------------------- #
# Codex, to prove the pipeline is not Claude-shaped
# --------------------------------------------------------------------------- #


async def test_codex_runs_through_the_same_pipeline(
    managed_services, agent_runner, supervisor_factory, git_repository, agent_lines
) -> None:
    spec, assignment, workspace = await prepared_assignment(
        managed_services, git_repository, "codex"
    )
    agent_runner.register_stream(
        ["codex"], ScriptedStream(stdout_lines=tuple(agent_lines("codex-events.jsonl")))
    )
    supervisor = supervisor_factory(managed_services, agent_runner)

    report = await supervisor.run(request_for(spec, assignment, workspace))

    assert report.record.status is ExecutionStatus.SUCCEEDED
    assert report.record.session is not None
    assert report.record.session.native_id == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    assert report.record.summary == "Orders screen now calls the endpoint"
    assert "codex" in report.record.invocation_profile
