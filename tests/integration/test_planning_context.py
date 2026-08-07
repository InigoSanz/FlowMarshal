"""What a planner is allowed to see, against a real repository.

The collector reads only what git tracks, and of that only a whitelist of
manifests. Everything else is described, not read.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from flowmarshal.application.create_task import CreateTaskService, NewTaskRequest
from flowmarshal.application.planning_context import ContextLimits, PlanningContextCollector

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


@pytest.fixture
def services(services_factory, git_client):
    return services_factory(git_client)


@pytest.fixture
def collector(git_client, fixed_clock) -> PlanningContextCollector:
    return PlanningContextCollector(git_client, fixed_clock)


async def write(run_git, repository: Path, relative: str, content: str, *, commit=True) -> Path:
    target = repository / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    if commit:
        await run_git(repository, "add", "--", relative)
        await run_git(repository, "commit", "-m", f"Add {relative}")
    return target


async def spec_for(services, repository: Path):
    created = await CreateTaskService(services).execute(
        NewTaskRequest(
            title="Gestion de devoluciones",
            cwd=repository,
            acceptance_criteria=("La operacion se persiste",),
            constraints=("No realizar push",),
        )
    )
    return created.spec


async def collect(collector, services, repository: Path, agents=("fake",)):
    return await collector.collect(
        await spec_for(services, repository), candidate_agents=list(agents)
    )


# --------------------------------------------------------------------------- #
# What is collected
# --------------------------------------------------------------------------- #


async def test_the_context_describes_the_task_and_its_repository(
    collector, services, git_repository
) -> None:
    context = await collect(collector, services, git_repository)

    assert context.title == "Gestion de devoluciones"
    assert context.acceptance_criteria == ["AC-001 La operacion se persiste"]
    assert context.constraints == ["No realizar push"]
    assert context.base_branch == "main"
    assert context.base_commit is not None
    assert context.candidate_agents == ["fake"]
    assert context.inventory.tracked_file_count == 1
    assert context.inventory.top_level_entries == ["README.md"]


async def test_technologies_come_from_marker_files_not_from_guessing(
    collector, services, git_repository, run_git
) -> None:
    await write(run_git, git_repository, "pyproject.toml", '[project]\nname = "pedidos"\n')
    await write(run_git, git_repository, "frontend/package.json", '{"name": "web"}\n')

    context = await collect(collector, services, git_repository)

    assert context.inventory.detected_technologies == ["Node.js", "Python"]


async def test_only_whitelisted_manifests_have_their_contents_read(
    collector, services, git_repository, run_git
) -> None:
    """FlowMarshal does not read the repository's source code."""
    await write(run_git, git_repository, "pyproject.toml", '[project]\nname = "pedidos"\n')
    await write(run_git, git_repository, "src/api/orders.py", "SECRET_LOGIC = 42\n")

    context = await collect(collector, services, git_repository)

    read = {item.path for item in context.files}
    assert read == {"pyproject.toml"}
    assert "src/api/orders.py" in context.inventory.sample_paths
    assert all("SECRET_LOGIC" not in item.content for item in context.files)


async def test_an_untracked_manifest_is_not_read(
    collector, services, git_repository, run_git
) -> None:
    await write(run_git, git_repository, "package.json", '{"name": "web"}\n', commit=False)

    context = await collect(collector, services, git_repository)

    assert context.files == []
    assert context.inventory.tracked_file_count == 1


async def test_a_committed_env_file_is_never_read(
    collector, services, git_repository, run_git
) -> None:
    """Depressingly common, and exactly what must not reach a planner."""
    await write(run_git, git_repository, ".env", "DATABASE_PASSWORD=hunter2\n")
    await write(run_git, git_repository, "package.json", '{"name": "web"}\n')

    context = await collect(collector, services, git_repository)

    assert [item.path for item in context.files] == ["package.json"]
    assert "hunter2" not in str(context.model_dump())


async def test_a_file_over_the_limit_is_truncated_and_said_to_be(
    services, git_client, fixed_clock, git_repository, run_git
) -> None:
    collector = PlanningContextCollector(
        git_client, fixed_clock, limits=ContextLimits(max_file_bytes=64, max_total_bytes=4096)
    )
    await write(run_git, git_repository, "package.json", "x" * 500)

    context = await collect(collector, services, git_repository)

    included = context.files[0]
    assert len(included.content) == 64
    assert included.size_bytes == 500
    assert included.truncated
    assert context.truncated_files == ["package.json"]


async def test_the_total_budget_stops_the_collection(
    services, git_client, fixed_clock, git_repository, run_git
) -> None:
    collector = PlanningContextCollector(
        git_client, fixed_clock, limits=ContextLimits(max_file_bytes=1024, max_total_bytes=32)
    )
    await write(run_git, git_repository, "package.json", "y" * 100)
    await write(run_git, git_repository, "pyproject.toml", "z" * 100)

    context = await collect(collector, services, git_repository)

    assert context.total_content_bytes <= 32
    assert context.truncated_files


async def test_the_inventory_is_bounded_and_says_when_it_was_cut(
    services, git_client, fixed_clock, git_repository, run_git
) -> None:
    collector = PlanningContextCollector(
        git_client, fixed_clock, limits=ContextLimits(max_inventory_entries=2, max_sample_paths=1)
    )
    for index in range(4):
        await write(run_git, git_repository, f"src/file{index}.py", "pass\n", commit=False)
    await run_git(git_repository, "add", "src")
    await run_git(git_repository, "commit", "-m", "Add sources")

    context = await collect(collector, services, git_repository)

    assert context.inventory.tracked_file_count == 5
    assert context.inventory.truncated
    assert len(context.inventory.sample_paths) == 1


async def test_the_project_instructions_are_included_as_untrusted_text(
    collector, services, git_repository, run_git
) -> None:
    await write(
        run_git,
        git_repository,
        ".flowmarshal/instructions.md",
        "# Instrucciones\n\nUsar espanol en los commits.\n",
    )

    context = await collect(collector, services, git_repository)

    assert context.project_instructions is not None
    assert "espanol" in context.project_instructions


async def test_verification_check_names_are_read_but_never_run(
    collector, services, git_repository, run_git, verification_suite_file
) -> None:
    verification_suite_file(git_repository, "tests", "lint")
    await run_git(git_repository, "add", ".flowmarshal/verification.yaml")
    await run_git(git_repository, "commit", "-m", "Add the verification suite")

    context = await collect(collector, services, git_repository)

    assert context.verification_check_names == ["tests", "lint"]


async def test_a_repository_git_cannot_list_still_yields_a_usable_context(
    collector, services, git_repository, monkeypatch
) -> None:
    """A planner with an empty inventory can still propose something."""
    from flowmarshal.git.cli_client import GitCliClient

    spec = await spec_for(services, git_repository)

    async def refuse(self, root: Path) -> None:
        from flowmarshal.errors import GitCommandError

        raise GitCommandError("ls-files", "not a repository")

    monkeypatch.setattr(GitCliClient, "list_tracked_files", refuse)

    context = await collector.collect(spec, candidate_agents=["fake"])

    assert context.inventory.tracked_file_count == 0
    assert context.files == []
    assert context.title == "Gestion de devoluciones"


# --------------------------------------------------------------------------- #
# The snapshot
# --------------------------------------------------------------------------- #


async def test_the_snapshot_records_provenance_not_content(
    collector, services, git_repository, run_git
) -> None:
    await write(run_git, git_repository, "package.json", '{"name": "web"}\n')
    context = await collect(collector, services, git_repository)

    snapshot = await collector.snapshot(context, plan_id="PLAN-00000001", revision=2)

    assert snapshot.plan_id == "PLAN-00000001"
    assert snapshot.revision == 2
    assert snapshot.included_files == ["package.json"]
    assert snapshot.file_digests["package.json"].startswith("sha256:")
    assert snapshot.base_commit == context.base_commit
    assert snapshot.limits["max_file_bytes"] > 0
    assert '{"name": "web"}' not in str(snapshot.model_dump())
