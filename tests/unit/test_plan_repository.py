"""Plan artefacts on disk: written once, verified on read."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

import pytest
import yaml

from flowmarshal.domain.plans import PlanRevisionContent, PlanStatus, TaskPlan
from flowmarshal.errors import PlanArtifactError, PlanDigestMismatchError, UnsupportedSchemaError
from flowmarshal.planning.serializer import DIGEST_PREFIX

CREATED_AT = datetime(2026, 8, 6, 11, 0, tzinfo=UTC)
TASK_ID = "FM-20260806-00000001"
PLAN_ID = "PLAN-00000001"


@pytest.fixture
def revision(plan_document_factory):
    def build(number: int = 1) -> PlanRevisionContent:
        return plan_document_factory(TASK_ID).into_revision(
            plan_id=PLAN_ID,
            revision=number,
            created_at=CREATED_AT,
            coordinator_agent="fake",
        )

    return build


async def test_writes_a_revision_and_reports_a_verifiable_digest(plan_repository, revision) -> None:
    stored = await plan_repository.write_revision(revision())

    payload = stored.path.read_bytes()
    assert stored.digest == DIGEST_PREFIX + hashlib.sha256(payload).hexdigest()
    assert stored.relative_path == "plans/PLAN-00000001/revisions/0001.yaml"
    assert yaml.safe_load(payload.decode("utf-8"))["revision"] == 1


async def test_a_revision_is_never_overwritten(plan_repository, revision) -> None:
    await plan_repository.write_revision(revision())

    with pytest.raises(PlanArtifactError, match="immutable"):
        await plan_repository.write_revision(revision())


async def test_a_second_revision_leaves_the_first_untouched(plan_repository, revision) -> None:
    first = await plan_repository.write_revision(revision(1))
    before = first.path.read_bytes()

    second = await plan_repository.write_revision(revision(2))

    assert second.path != first.path
    assert first.path.read_bytes() == before


async def test_reads_back_exactly_what_was_written(plan_repository, revision) -> None:
    original = revision()
    stored = await plan_repository.write_revision(original)

    loaded = await plan_repository.read_revision(TASK_ID, PLAN_ID, 1, expected_digest=stored.digest)

    assert loaded == original


async def test_an_edited_artefact_is_reported_rather_than_returned(
    plan_repository, revision
) -> None:
    """The digest is what an approval refers to, so a changed file is not it."""
    stored = await plan_repository.write_revision(revision())
    stored.path.write_text(
        stored.path.read_text(encoding="utf-8").replace("SINGLE", "PARALLEL"), encoding="utf-8"
    )

    with pytest.raises(PlanDigestMismatchError) as error:
        await plan_repository.read_revision(TASK_ID, PLAN_ID, 1, expected_digest=stored.digest)

    assert PLAN_ID in str(error.value)


async def test_a_missing_revision_says_where_it_should_be(plan_repository) -> None:
    with pytest.raises(PlanArtifactError, match="missing"):
        await plan_repository.read_revision(TASK_ID, PLAN_ID, 7)


async def test_a_revision_from_a_future_schema_is_refused(plan_repository, revision) -> None:
    stored = await plan_repository.write_revision(revision())
    payload = yaml.safe_load(stored.path.read_text(encoding="utf-8"))
    payload["schema_version"] = 99
    stored.path.write_text(yaml.safe_dump(payload, sort_keys=True), encoding="utf-8")

    with pytest.raises(UnsupportedSchemaError):
        await plan_repository.read_revision(TASK_ID, PLAN_ID, 1)


async def test_discarding_only_removes_the_revision_it_was_given(plan_repository, revision) -> None:
    first = await plan_repository.write_revision(revision(1))
    second = await plan_repository.write_revision(revision(2))

    await plan_repository.discard_revision(TASK_ID, PLAN_ID, 2)

    assert first.path.is_file()
    assert not second.path.is_file()


async def test_discarding_something_that_is_already_gone_is_not_an_error(
    plan_repository,
) -> None:
    await plan_repository.discard_revision(TASK_ID, PLAN_ID, 1)


async def test_the_summary_is_a_convenience_copy_that_may_be_rewritten(
    plan_repository,
) -> None:
    plan = TaskPlan(
        plan_id=PLAN_ID,
        task_id=TASK_ID,
        status=PlanStatus.PROPOSED,
        coordinator_agent="fake",
        created_at=CREATED_AT,
        updated_at=CREATED_AT,
    )

    path = await plan_repository.write_summary(plan)
    await plan_repository.write_summary(plan.model_copy(update={"status": PlanStatus.REJECTED}))

    assert yaml.safe_load(path.read_text(encoding="utf-8"))["status"] == "REJECTED"


async def test_a_context_snapshot_is_absent_until_one_is_written(plan_repository, revision) -> None:
    await plan_repository.write_revision(revision())

    assert await plan_repository.read_context(TASK_ID, PLAN_ID, 1) is None
