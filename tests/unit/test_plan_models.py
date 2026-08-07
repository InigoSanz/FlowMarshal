"""Plan documents, revisions and their digests."""

from __future__ import annotations

import re
from datetime import UTC, datetime

import pytest
import yaml
from pydantic import ValidationError

from flowmarshal.domain.plans import (
    MAX_ASSIGNMENTS,
    PLAN_SCHEMA_VERSION,
    PlanDocument,
    PlannedAssignment,
    PlanStatus,
    PlanStrategy,
    acceptance_criterion_id,
    acceptance_criterion_ids,
)
from flowmarshal.planning.serializer import (
    DIGEST_PREFIX,
    canonical_bytes,
    canonical_text,
    compute_digest,
)

CREATED_AT = datetime(2026, 8, 6, 11, 0, tzinfo=UTC)


def revision_of(document: PlanDocument, *, revision: int = 1):
    return document.into_revision(
        plan_id="PLAN-00000001",
        revision=revision,
        created_at=CREATED_AT,
        coordinator_agent="fake",
    )


# --------------------------------------------------------------------------- #
# Acceptance criterion identifiers
# --------------------------------------------------------------------------- #


def test_acceptance_criterion_ids_are_derived_from_position() -> None:
    assert acceptance_criterion_id(0) == "AC-001"
    assert acceptance_criterion_id(11) == "AC-012"
    assert acceptance_criterion_ids(["one", "two"]) == ("AC-001", "AC-002")
    assert acceptance_criterion_ids([]) == ()


# --------------------------------------------------------------------------- #
# Planned assignments
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("key", ["API", "with space", "-leading", "ñ", "x" * 41, ""])
def test_rejects_keys_that_are_not_boring(key: str) -> None:
    with pytest.raises(ValidationError):
        PlannedAssignment(key=key, agent="fake", role="implementation", goal="Do it")


def test_an_assignment_may_not_depend_on_itself() -> None:
    with pytest.raises(ValidationError, match="depends on itself"):
        PlannedAssignment(
            key="api", agent="fake", role="implementation", goal="Do it", depends_on=["api"]
        )


def test_a_dependency_may_not_be_listed_twice() -> None:
    with pytest.raises(ValidationError, match="twice"):
        PlannedAssignment(
            key="api",
            agent="fake",
            role="implementation",
            goal="Do it",
            depends_on=["schema", "schema"],
        )


def test_owned_claims_exclude_read_only_scopes(planned_assignment_factory) -> None:
    assignment = planned_assignment_factory("api", owns=["src/api/**"], reads=["docs/api.md"])

    assert [item.pattern for item in assignment.owned_claims] == ["src/api/**"]
    assert len(assignment.path_claims) == 2


# --------------------------------------------------------------------------- #
# Documents
# --------------------------------------------------------------------------- #


def test_duplicate_assignment_keys_are_refused(
    plan_document_factory, planned_assignment_factory
) -> None:
    with pytest.raises(ValidationError, match="more than once"):
        plan_document_factory(
            "FM-20260806-00000001",
            assignments=[
                planned_assignment_factory("api"),
                planned_assignment_factory("api", goal="Again"),
            ],
        )


def test_a_document_needs_at_least_one_assignment() -> None:
    with pytest.raises(ValidationError):
        PlanDocument(
            task_id="FM-20260806-00000001",
            strategy=PlanStrategy(summary="Nothing to do"),
            assignments=[],
        )


def test_a_document_refuses_more_than_the_assignment_cap(
    plan_document_factory, planned_assignment_factory
) -> None:
    with pytest.raises(ValidationError):
        plan_document_factory(
            "FM-20260806-00000001",
            assignments=[
                planned_assignment_factory(f"item-{index}") for index in range(MAX_ASSIGNMENTS + 1)
            ],
        )


def test_an_unknown_field_is_a_typo_not_an_extension(plan_document_factory) -> None:
    payload = plan_document_factory("FM-20260806-00000001").model_dump(mode="json")
    payload["strategyy"] = {"summary": "typo"}

    with pytest.raises(ValidationError):
        PlanDocument.model_validate(payload)


def test_generated_fields_in_a_document_are_accepted_and_then_replaced(
    plan_document_factory,
) -> None:
    """``plan show`` output can be edited and fed straight back in.

    The plan id in the file is deliberately ignored: trusting it would let one
    import overwrite another plan's history.
    """
    payload = plan_document_factory("FM-20260806-00000001").model_dump(mode="json")
    payload |= {
        "plan_id": "PLAN-SOMEONE-ELSE",
        "revision": 99,
        "digest": "sha256:0000",
        "created_at": "2020-01-01T00:00:00Z",
    }

    document = PlanDocument.model_validate(payload)
    revision = document.into_revision(
        plan_id="PLAN-00000007",
        revision=3,
        created_at=CREATED_AT,
        coordinator_agent="fake",
    )

    assert document.plan_id == "PLAN-SOMEONE-ELSE"
    assert revision.plan_id == "PLAN-00000007"
    assert revision.revision == 3
    assert revision.created_at == CREATED_AT
    assert not hasattr(revision, "digest")


def test_the_caller_decides_who_coordinated_not_the_document(plan_document_factory) -> None:
    """FlowMarshal knows which agent it asked; a document that says otherwise is wrong.

    Importers pass the document's own value, because an imported plan has no
    real coordinator to contradict.
    """
    document = plan_document_factory("FM-20260806-00000001", coordinator_agent="codex")

    generated = revision_of(document)
    imported = document.into_revision(
        plan_id="PLAN-00000001",
        revision=1,
        created_at=CREATED_AT,
        coordinator_agent=document.coordinator_agent or "manual",
    )

    assert generated.coordinator_agent == "fake"
    assert imported.coordinator_agent == "codex"


def test_a_revision_exposes_its_keys(plan_document_factory, planned_assignment_factory) -> None:
    document = plan_document_factory(
        "FM-20260806-00000001",
        assignments=[planned_assignment_factory("api"), planned_assignment_factory("web")],
    )

    revision = revision_of(document)

    assert revision.keys == ("api", "web")
    assert revision.assignment("web") is not None
    assert revision.assignment("absent") is None


# --------------------------------------------------------------------------- #
# Canonical form and digests
# --------------------------------------------------------------------------- #


def test_the_canonical_form_sorts_keys_so_field_order_cannot_change_a_digest(
    plan_document_factory,
) -> None:
    revision = revision_of(plan_document_factory("FM-20260806-00000001"))

    text = canonical_text(revision)
    top_level = [line.split(":")[0] for line in text.splitlines() if re.match(r"^[a-z_]+:", line)]

    assert top_level == sorted(top_level)
    assert yaml.safe_load(text)["plan_id"] == "PLAN-00000001"


def test_the_digest_is_the_sha256_of_the_bytes_on_disk(plan_document_factory) -> None:
    """Verifiable with any checksum tool, which is the point of the prefix."""
    import hashlib

    revision = revision_of(plan_document_factory("FM-20260806-00000001"))
    payload = canonical_bytes(revision)

    assert compute_digest(revision) == DIGEST_PREFIX + hashlib.sha256(payload).hexdigest()


def test_an_unchanged_revision_keeps_its_digest(plan_document_factory) -> None:
    revision = revision_of(plan_document_factory("FM-20260806-00000001"))
    same = revision.model_copy(deep=True)

    assert compute_digest(revision) == compute_digest(same)


def test_any_change_changes_the_digest(plan_document_factory, planned_assignment_factory) -> None:
    revision = revision_of(plan_document_factory("FM-20260806-00000001"))
    edited = revision.model_copy(
        update={
            "assignments": [planned_assignment_factory("implementation", goal="Something else")]
        }
    )

    assert compute_digest(revision) != compute_digest(edited)


def test_the_schema_version_travels_with_the_revision(plan_document_factory) -> None:
    revision = revision_of(plan_document_factory("FM-20260806-00000001"))

    assert revision.schema_version == PLAN_SCHEMA_VERSION
    assert yaml.safe_load(canonical_text(revision))["schema_version"] == PLAN_SCHEMA_VERSION


# --------------------------------------------------------------------------- #
# Plan status
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("status", "frozen"),
    [
        (PlanStatus.PROPOSED, False),
        (PlanStatus.APPROVED, True),
        (PlanStatus.REJECTED, True),
        (PlanStatus.SUPERSEDED, True),
    ],
)
def test_which_statuses_freeze_a_plan(status: PlanStatus, frozen: bool) -> None:
    from flowmarshal.domain.plans import TaskPlan

    plan = TaskPlan(
        plan_id="PLAN-00000001",
        task_id="FM-20260806-00000001",
        status=status,
        coordinator_agent="fake",
        created_at=CREATED_AT,
        updated_at=CREATED_AT,
    )

    assert plan.is_frozen is frozen
    assert plan.latest is None
    assert plan.latest_revision_number == 0
    assert plan.revision(1) is None
