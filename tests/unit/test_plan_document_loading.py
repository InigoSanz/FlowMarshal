"""Reading a plan file: bounded, validated and never trusted."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from flowmarshal.application.plan_authoring import MAX_IMPORT_BYTES, load_plan_document
from flowmarshal.errors import PlanArtifactError

TASK_ID = "FM-20260806-00000001"


@pytest.fixture
def plan_file(tmp_path: Path, plan_document_factory):
    def write(payload: object | None = None, *, name: str = "plan.yaml") -> Path:
        target = tmp_path / name
        document = (
            payload
            if payload is not None
            else plan_document_factory(TASK_ID).model_dump(mode="json")
        )
        target.write_text(yaml.safe_dump(document, sort_keys=True), encoding="utf-8")
        return target

    return write


def test_reads_a_valid_document(plan_file) -> None:
    document = load_plan_document(plan_file(), expected_task_id=TASK_ID)

    assert document.task_id == TASK_ID
    assert document.assignments


def test_a_missing_file_says_so(tmp_path: Path) -> None:
    with pytest.raises(PlanArtifactError, match="does not exist"):
        load_plan_document(tmp_path / "absent.yaml", expected_task_id=TASK_ID)


def test_a_file_over_the_size_limit_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "huge.yaml"
    target.write_bytes(b"# padding\n" * (MAX_IMPORT_BYTES // 5))

    with pytest.raises(PlanArtifactError, match="byte limit"):
        load_plan_document(target, expected_task_id=TASK_ID)


def test_a_file_that_is_not_utf8_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "plan.yaml"
    target.write_bytes(b"task_id: \xff\xfe\n")

    with pytest.raises(PlanArtifactError, match="UTF-8"):
        load_plan_document(target, expected_task_id=TASK_ID)


def test_broken_yaml_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "plan.yaml"
    target.write_text("assignments: [unclosed\n", encoding="utf-8")

    with pytest.raises(PlanArtifactError, match="not valid YAML"):
        load_plan_document(target, expected_task_id=TASK_ID)


def test_a_deeply_nested_document_is_refused(tmp_path: Path) -> None:
    """A YAML bomb is not a plan, however syntactically valid it is."""
    target = tmp_path / "plan.yaml"
    payload: object = "deep"
    for _ in range(40):
        payload = [payload]
    target.write_text(yaml.safe_dump({"task_id": TASK_ID, "nested": payload}), encoding="utf-8")

    with pytest.raises(PlanArtifactError, match="deep"):
        load_plan_document(target, expected_task_id=TASK_ID)


def test_a_document_from_another_schema_version_is_refused(
    plan_file, plan_document_factory
) -> None:
    payload = plan_document_factory(TASK_ID).model_dump(mode="json")
    payload["schema_version"] = 2

    with pytest.raises(PlanArtifactError, match="schema_version"):
        load_plan_document(plan_file(payload), expected_task_id=TASK_ID)


def test_a_document_for_another_task_is_refused(plan_file, plan_document_factory) -> None:
    payload = plan_document_factory("FM-20260806-99999999").model_dump(mode="json")

    with pytest.raises(PlanArtifactError, match="belongs to one task"):
        load_plan_document(plan_file(payload), expected_task_id=TASK_ID)


def test_the_validation_errors_are_summarised_with_their_location(
    plan_file, plan_document_factory
) -> None:
    payload = plan_document_factory(TASK_ID).model_dump(mode="json")
    payload["assignments"][0]["key"] = "NOT A KEY"

    with pytest.raises(PlanArtifactError) as error:
        load_plan_document(plan_file(payload), expected_task_id=TASK_ID)

    assert "assignments.0" in str(error.value)
