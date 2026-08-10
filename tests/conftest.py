"""Shared fixtures.

Three invariants hold for the whole suite:

* no test ever reads the developer's real ``%USERPROFILE%\\.flowmarshal``;
* no test ever writes to the real ``%LOCALAPPDATA%\\FlowMarshal``;
* no test ever launches ``claude``, ``codex``, ``agent`` or ``agy``.
"""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from flowmarshal.agents.base import ExecutableResolver
from flowmarshal.agents.fake import FakeAgentAdapter
from flowmarshal.agents.managed_base import ManagedCliAgentAdapter
from flowmarshal.agents.registry import AgentRegistry, build_registry
from flowmarshal.application.capabilities import AgentCapabilityService
from flowmarshal.application.dependencies import TaskServices
from flowmarshal.application.supervisor import AgentExecutionSupervisor
from flowmarshal.config.models import AgentSettings, ExecutionSettings, FlowMarshalConfig
from flowmarshal.domain.agents import AgentAdapter
from flowmarshal.domain.clock import FixedClock
from flowmarshal.domain.events import TaskEventFactory
from flowmarshal.domain.git import GitClient
from flowmarshal.domain.ids import SequentialIdGenerator
from flowmarshal.domain.path_claims import PathClaim, PathClaimMode
from flowmarshal.domain.plans import (
    IntegrationPlan,
    PlanDocument,
    PlanExecutionMode,
    PlannedAssignment,
    PlanStrategy,
    VerificationStrategy,
)
from flowmarshal.domain.process import ProcessRequest
from flowmarshal.git.cli_client import GitCliClient
from flowmarshal.processes.asyncio_runner import AsyncioProcessRunner
from flowmarshal.processes.executables import ResolvedExecutable
from flowmarshal.processes.fake import FakeProcessRunner
from flowmarshal.projection.task_projector import TaskProjector
from flowmarshal.storage.checkpoint_repository import FileSystemCheckpointRepository
from flowmarshal.storage.event_store import JsonlEventStore
from flowmarshal.storage.execution_repository import FileSystemExecutionRepository
from flowmarshal.storage.layout import StorageLayout
from flowmarshal.storage.lease import FileTaskLeaseManager
from flowmarshal.storage.plan_repository import FileSystemPlanRepository
from flowmarshal.storage.task_repository import FileSystemTaskRepository
from flowmarshal.storage.workspace_paths import WORKTREE_DIRNAME, WorkspacePathPolicy
from flowmarshal.storage.workspace_repository import FileSystemWorkspaceRepository

FIXTURES_DIR = Path(__file__).parent / "fixtures"

#: Directory name exercising the Windows path handling we care about.
DIRECTORY_WITH_SPACES = "Repositorio Personal"

#: Pinned so ids, timestamps and task ids are reproducible across runs.
FIXED_NOW = datetime(2026, 8, 6, 11, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def isolated_flowmarshal_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch) -> Path:
    """Point the global configuration at a throwaway directory."""
    home = tmp_path_factory.mktemp("flowmarshal-home")
    monkeypatch.setenv("FLOWMARSHAL_HOME", str(home))
    monkeypatch.delenv("FLOWMARSHAL_CONFIG_FILE", raising=False)
    return home


@pytest.fixture(autouse=True)
def isolated_storage_root(tmp_path_factory: pytest.TempPathFactory, monkeypatch) -> Path:
    """Redirect the data root away from the real machine.

    Setting ``%LOCALAPPDATA%`` is *not* enough: on Windows platformdirs asks the
    Win32 API for that folder and ignores the variable, so the suite would write
    real tasks into the developer's own ``%LOCALAPPDATA%\\FlowMarshal``. The
    explicit ``FLOWMARSHAL_STORAGE_ROOT`` override is what actually isolates it.
    """
    root = tmp_path_factory.mktemp("local app data") / "FlowMarshal"
    monkeypatch.setenv("FLOWMARSHAL_STORAGE_ROOT", str(root))
    monkeypatch.setenv("LOCALAPPDATA", str(root.parent))
    monkeypatch.setenv("XDG_DATA_HOME", str(root.parent))
    return root


@pytest.fixture(autouse=True)
def wide_console(monkeypatch) -> None:
    """Stop Rich from wrapping output, so assertions can match whole lines."""
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setenv("TERM", "dumb")


@pytest.fixture
def fixtures_dir() -> Path:
    """Directory holding the checked-in YAML fixtures."""
    return FIXTURES_DIR


@pytest.fixture
def path_with_spaces(tmp_path: Path) -> Path:
    """A directory whose name contains a space, created for the test."""
    target = tmp_path / DIRECTORY_WITH_SPACES
    target.mkdir()
    return target


@pytest.fixture
def default_config() -> FlowMarshalConfig:
    """The configuration FlowMarshal uses when no file exists."""
    return FlowMarshalConfig()


@pytest.fixture
def git_available() -> bool:
    """Whether a real ``git`` executable is on PATH."""
    return shutil.which("git") is not None


@pytest.fixture
def resolver_factory():
    """Build an executable resolver backed by a dict instead of the real PATH.

    Keeping PATH out of unit tests is what makes them deterministic on a
    machine where some of the agent CLIs happen to be installed.
    """

    def build(available: dict[str, str] | None = None) -> ExecutableResolver:
        table = available or {}

        def resolve(name: str) -> ResolvedExecutable | None:
            target = table.get(name)
            if target is None:
                return None
            return ResolvedExecutable(requested=name, path=Path(target))

        return resolve

    return build


@pytest.fixture
def settings_factory():
    """Build an ``AgentSettings`` with test-friendly defaults."""

    def build(**overrides: object) -> AgentSettings:
        values: dict[str, object] = {"executable": "fake-cli"}
        values.update(overrides)
        return AgentSettings(**values)

    return build


# --------------------------------------------------------------------------- #
# Phase 2: task lifecycle
# --------------------------------------------------------------------------- #


@pytest.fixture
def fixed_clock() -> FixedClock:
    """A clock that advances one second per call, from a pinned instant."""
    return FixedClock(FIXED_NOW)


@pytest.fixture
def sequential_ids() -> SequentialIdGenerator:
    """Deterministic id generator, so tests can name exact ids."""
    return SequentialIdGenerator()


@pytest.fixture
def storage_layout(path_with_spaces: Path) -> StorageLayout:
    """Storage rooted under a directory whose name contains a space."""
    return StorageLayout(root=path_with_spaces / "FlowMarshal data")


@pytest.fixture
def workspace_paths(storage_layout: StorageLayout) -> WorkspacePathPolicy:
    """Worktree root under the temporary storage, never the real machine.

    The threshold is generous because pytest's own temporary directory names
    are long; path-length behaviour has its own dedicated tests.
    """
    return WorkspacePathPolicy(
        root=storage_layout.root / WORKTREE_DIRNAME,
        warning_threshold=4096,
    )


@pytest.fixture
def event_store(storage_layout: StorageLayout) -> JsonlEventStore:
    """A JSONL event store over the temporary storage root."""
    return JsonlEventStore(storage_layout)


@pytest.fixture
def fake_agent(fixed_clock: FixedClock) -> FakeAgentAdapter:
    """The built-in fake agent, wired to the pinned clock."""
    return FakeAgentAdapter(clock=fixed_clock)


@pytest.fixture
def services_factory(
    storage_layout: StorageLayout,
    workspace_paths: WorkspacePathPolicy,
    fixed_clock: FixedClock,
    sequential_ids: SequentialIdGenerator,
    fake_agent: FakeAgentAdapter,
):
    """Assemble :class:`TaskServices` with every dependency substitutable."""

    def build(
        git: GitClient,
        *,
        agent: AgentAdapter | None = None,
        agents: Sequence[AgentAdapter] | None = None,
        config: FlowMarshalConfig | None = None,
        layout: StorageLayout | None = None,
        paths: WorkspacePathPolicy | None = None,
    ) -> TaskServices:
        resolved_layout = layout or storage_layout
        resolved_config = config or FlowMarshalConfig()

        # The real adapters resolve nothing, so they stay non-executable and a
        # test can never accidentally reach a real CLI.
        registry = build_registry(
            resolved_config,
            FakeProcessRunner(),
            resolver=lambda _name: None,
            clock=fixed_clock,
        )
        replacements = list(agents) if agents is not None else [agent or fake_agent]
        replaced = {item.agent_id for item in replacements}
        adapters: list[AgentAdapter] = [item for item in registry if item.agent_id not in replaced]
        adapters.extend(replacements)

        return TaskServices(
            repository=FileSystemTaskRepository(resolved_layout),
            events=JsonlEventStore(resolved_layout),
            checkpoints=FileSystemCheckpointRepository(resolved_layout),
            workspaces=FileSystemWorkspaceRepository(resolved_layout),
            projector=TaskProjector(),
            registry=AgentRegistry(adapters),
            git=git,
            clock=fixed_clock,
            ids=sequential_ids,
            event_factory=TaskEventFactory(fixed_clock, sequential_ids),
            workspace_paths=paths or workspace_paths,
        )

    return build


# --------------------------------------------------------------------------- #
# Phase 4: planning
# --------------------------------------------------------------------------- #

#: The task id written into the checked-in plan fixtures. Rewritten per test,
#: because a plan belongs to exactly one task and task ids are generated.
PLAN_TEMPLATE_TASK_ID = "FM-20260806-TEMPLATE"

PLAN_FIXTURES_DIR = FIXTURES_DIR / "plans"


@pytest.fixture
def plan_repository(storage_layout: StorageLayout) -> FileSystemPlanRepository:
    """Plan artefacts under the temporary storage root."""
    return FileSystemPlanRepository(storage_layout)


@pytest.fixture
def plan_fixture(tmp_path: Path):
    """Copy a checked-in plan fixture, retargeted at a real task.

    The files under ``tests/fixtures/plans`` are readable documents rather than
    string templates; only the placeholder task id is substituted.
    """

    def build(name: str, task_id: str) -> Path:
        source = PLAN_FIXTURES_DIR / name
        text = source.read_text(encoding="utf-8").replace(PLAN_TEMPLATE_TASK_ID, task_id)
        target = tmp_path / "plans" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return target

    return build


@pytest.fixture
def planned_assignment_factory():
    """Build a :class:`PlannedAssignment` with sensible defaults."""

    def build(
        key: str,
        *,
        agent: str = "fake",
        role: str = "implementation",
        goal: str | None = None,
        depends_on: Sequence[str] = (),
        owns: Sequence[str] = (),
        reads: Sequence[str] = (),
        acceptance_criteria: Sequence[str] = (),
        deliverables: Sequence[str] | None = None,
    ) -> PlannedAssignment:
        claims = [PathClaim(pattern=item, mode=PathClaimMode.OWNER) for item in owns]
        claims.extend(PathClaim(pattern=item, mode=PathClaimMode.READ_ONLY) for item in reads)
        return PlannedAssignment(
            key=key,
            agent=agent,
            role=role,
            goal=goal or f"Do the {key} part",
            deliverables=list(deliverables if deliverables is not None else [f"{key} output"]),
            depends_on=list(depends_on),
            path_claims=claims,
            acceptance_criteria=list(acceptance_criteria),
        )

    return build


@pytest.fixture
def plan_document_factory(planned_assignment_factory):
    """Build a :class:`PlanDocument` around a set of planned assignments."""

    def build(
        task_id: str,
        *,
        assignments: Sequence[PlannedAssignment] | None = None,
        coordinator_agent: str = "fake",
        candidate_agents: Sequence[str] = ("fake",),
        execution_mode: PlanExecutionMode = PlanExecutionMode.SINGLE,
        summary: str = "One assignment covering the whole task",
        integration: IntegrationPlan | None = None,
        verification: VerificationStrategy | None = None,
    ) -> PlanDocument:
        items = list(
            assignments
            if assignments is not None
            else [planned_assignment_factory("implementation", owns=["src/**"])]
        )
        return PlanDocument(
            task_id=task_id,
            coordinator_agent=coordinator_agent,
            candidate_agents=list(candidate_agents),
            strategy=PlanStrategy(summary=summary, execution_mode=execution_mode),
            assignments=items,
            integration=integration
            if integration is not None
            else IntegrationPlan(order=[item.key for item in items]),
            verification=verification if verification is not None else VerificationStrategy(),
        )

    return build


@pytest.fixture
def verification_suite_file():
    """Write a ``.flowmarshal/verification.yaml`` defining named checks.

    The commands are never executed in phase 4; they exist so a plan can name a
    check that really is defined.
    """

    def build(project_root: Path, *names: str) -> Path:
        directory = project_root / ".flowmarshal"
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / "verification.yaml"
        suite = {
            "version": 1,
            "commands": [
                {"name": name or "tests", "command": ["cmd.exe", "/c", "echo", name]}
                for name in (names or ("tests",))
            ],
        }
        target.write_text(yaml.safe_dump(suite, sort_keys=True), encoding="utf-8")
        return target

    return build


# --------------------------------------------------------------------------- #
# Phase 5: managed execution
# --------------------------------------------------------------------------- #

AGENT_FIXTURES_DIR = FIXTURES_DIR / "agents"


#: Executable names that cannot resolve on any machine. Used to guarantee that a
#: CLI test can never reach a real agent, even on a developer's laptop where
#: ``claude`` and ``codex`` are installed and authenticated.
ABSENT_EXECUTABLES = {
    "claude": "flowmarshal-absent-claude",
    "codex": "flowmarshal-absent-codex",
    "cursor": "flowmarshal-absent-cursor",
    "antigravity": "flowmarshal-absent-antigravity",
}


@pytest.fixture
def unreachable_real_agents():
    """Point every real agent at an executable that cannot exist.

    The suite's hard rule is that no test ever launches ``claude``, ``codex``,
    ``agent`` or ``agy``. Unit tests get there by injecting a resolver; a CLI
    test runs the real composition root, which reads the real PATH - so the
    guarantee has to come from configuration instead.
    """

    def apply(project_root: Path) -> Path:
        directory = project_root / ".flowmarshal"
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / "project.yaml"
        target.write_text(
            yaml.safe_dump(
                {
                    "version": 1,
                    "agents": {
                        agent_id: {"executable": executable}
                        for agent_id, executable in ABSENT_EXECUTABLES.items()
                    },
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        return target

    return apply


@pytest.fixture
def agent_fixture():
    """Read one of the checked-in provider output fixtures.

    They are synthetic and sanitised; see ``tests/fixtures/agents/README.md``.
    """

    def read(name: str) -> str:
        return (AGENT_FIXTURES_DIR / name).read_text(encoding="utf-8")

    return read


@pytest.fixture
def agent_lines(agent_fixture):
    """One provider fixture, split into the lines a process would emit."""

    def read(name: str) -> list[str]:
        return [line for line in agent_fixture(name).splitlines() if line.strip()]

    return read


@pytest.fixture
def managed_agent_factory(fixed_clock, resolver_factory, agent_fixture):
    """Build a real provider adapter whose CLI is a scripted fake process.

    The adapter is the production one - the same detection, the same argument
    building - with only the operating system replaced.
    """

    def build(
        adapter_type: type[ManagedCliAgentAdapter],
        *,
        executable: str = "cli",
        version: str = "1.0.0",
        help_name: str | None = None,
        help_text: str | None = None,
        installed: bool = True,
        runner: FakeProcessRunner | None = None,
        settings: AgentSettings | None = None,
    ) -> tuple[ManagedCliAgentAdapter, FakeProcessRunner]:
        resolved_runner = runner or FakeProcessRunner()
        agent_settings = settings or AgentSettings(executable=executable)

        if installed:
            resolved_help = help_text
            if resolved_help is None and help_name is not None:
                resolved_help = agent_fixture(help_name)
            resolved_runner.register([executable, "--version"], stdout=version)
            for arguments in (["--help"], ["exec", "--help"]):
                resolved_runner.register([executable, *arguments], stdout=resolved_help or "")

        available = {executable: f"C:/fake/{executable}.exe"} if installed else {}
        adapter = adapter_type(
            agent_settings,
            resolved_runner,
            resolver=resolver_factory(available),
            clock=fixed_clock,
        )
        return adapter, resolved_runner

    return build


@pytest.fixture
def execution_repository(storage_layout: StorageLayout) -> FileSystemExecutionRepository:
    """Execution logs and records under the temporary storage root."""
    return FileSystemExecutionRepository(storage_layout)


@pytest.fixture
def lease_manager(storage_layout: StorageLayout, fixed_clock: FixedClock) -> FileTaskLeaseManager:
    """Cross-process task lease over the temporary storage root."""
    return FileTaskLeaseManager(storage_layout, fixed_clock)


@pytest.fixture
def capability_service_factory(fixed_clock: FixedClock):
    """Build the capability service over a registry of test adapters."""

    def build(*adapters: AgentAdapter) -> AgentCapabilityService:
        return AgentCapabilityService(AgentRegistry(adapters), fixed_clock)

    return build


@pytest.fixture
def supervisor_factory(execution_repository, fixed_clock):
    """Assemble a supervisor over test doubles."""

    def build(
        services: TaskServices,
        runner: FakeProcessRunner,
        *,
        settings: ExecutionSettings | None = None,
    ) -> AgentExecutionSupervisor:
        return AgentExecutionSupervisor(
            services,
            execution_repository,
            AgentCapabilityService(services.registry, fixed_clock),
            runner,
            settings=settings or ExecutionSettings(),
        )

    return build


# --------------------------------------------------------------------------- #
# Real, temporary Git repositories
# --------------------------------------------------------------------------- #

#: Keeps the developer's global git configuration and hooks out of the tests.
GIT_ENV = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "FlowMarshal Test",
    "GIT_AUTHOR_EMAIL": "test@flowmarshal.invalid",
    "GIT_COMMITTER_NAME": "FlowMarshal Test",
    "GIT_COMMITTER_EMAIL": "test@flowmarshal.invalid",
}

requires_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


@pytest.fixture
def process_runner() -> AsyncioProcessRunner:
    """A real process runner, used only for git in the integration tests."""
    return AsyncioProcessRunner()


@pytest.fixture
def git_client(process_runner: AsyncioProcessRunner) -> GitCliClient:
    """A Git client backed by the real executable."""
    return GitCliClient(process_runner)


@pytest.fixture
def run_git(process_runner: AsyncioProcessRunner):
    """Run a git command in a directory and fail loudly if it did not work."""

    async def run(cwd: Path, *arguments: str) -> str:
        result = await process_runner.run(
            ProcessRequest(command=["git", *arguments], cwd=cwd, env=GIT_ENV)
        )
        assert result.succeeded, (
            f"git {' '.join(arguments)} failed: {result.stderr or result.detail}"
        )
        return result.stdout

    return run


@pytest.fixture
async def empty_repository(run_git, path_with_spaces: Path) -> Path:
    """A repository with no commits, in a directory whose name has a space."""
    repository = path_with_spaces / "pedidos api"
    repository.mkdir()
    await run_git(repository, "init", "--initial-branch=main")
    await run_git(repository, "config", "user.name", "FlowMarshal Test")
    await run_git(repository, "config", "user.email", "test@flowmarshal.invalid")
    return repository


@pytest.fixture
async def git_repository(run_git, empty_repository: Path) -> Path:
    """A repository with one commit on ``main``."""
    (empty_repository / "README.md").write_text("# pedidos api\n", encoding="utf-8")
    await run_git(empty_repository, "add", "README.md")
    await run_git(empty_repository, "commit", "-m", "Initial commit")
    return empty_repository
