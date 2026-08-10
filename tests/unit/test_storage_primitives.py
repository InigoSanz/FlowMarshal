"""Atomic writes, the storage layout, ids and the clock."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from flowmarshal.domain.clock import FixedClock, SystemClock, to_iso_z
from flowmarshal.domain.ids import SecretsIdGenerator, SequentialIdGenerator
from flowmarshal.errors import InvalidIdentifierError
from flowmarshal.storage.atomic_file import write_bytes_atomic, write_text_atomic, write_yaml_atomic
from flowmarshal.storage.layout import StorageLayout, is_task_id

# --------------------------------------------------------------------------- #
# Atomic writes
# --------------------------------------------------------------------------- #


def test_writes_bytes_and_leaves_no_temporary(path_with_spaces: Path) -> None:
    target = path_with_spaces / "datos.bin"

    write_bytes_atomic(target, b"\x00\x01\x02")

    assert target.read_bytes() == b"\x00\x01\x02"
    assert [item.name for item in path_with_spaces.iterdir()] == ["datos.bin"]


def test_replacing_an_existing_file_keeps_no_leftovers(path_with_spaces: Path) -> None:
    target = path_with_spaces / "estado.yaml"
    write_text_atomic(target, "primero\n")

    write_text_atomic(target, "segundo\n")

    assert target.read_text(encoding="utf-8") == "segundo\n"
    assert len(list(path_with_spaces.iterdir())) == 1


def test_creates_missing_parent_directories(path_with_spaces: Path) -> None:
    target = path_with_spaces / "tasks" / "FM-1" / "state.yaml"

    write_text_atomic(target, "hola\n")

    assert target.is_file()


def test_text_is_written_with_lf_endings(path_with_spaces: Path) -> None:
    target = path_with_spaces / "notas.md"

    write_text_atomic(target, "una\ndos\n")

    assert b"\r\n" not in target.read_bytes()


def test_non_ascii_content_round_trips(path_with_spaces: Path) -> None:
    target = path_with_spaces / "acentos.yaml"

    write_yaml_atomic(target, {"titulo": "cañón e integración"})

    assert yaml.safe_load(target.read_text(encoding="utf-8"))["titulo"] == "cañón e integración"


def test_yaml_preserves_field_order(path_with_spaces: Path) -> None:
    target = path_with_spaces / "orden.yaml"

    write_yaml_atomic(target, {"zeta": 1, "alfa": 2, "media": 3})

    assert target.read_text(encoding="utf-8").splitlines() == ["zeta: 1", "alfa: 2", "media: 3"]


def test_a_failed_write_does_not_replace_the_original(path_with_spaces: Path, monkeypatch) -> None:
    target = path_with_spaces / "estado.yaml"
    write_text_atomic(target, "original\n")

    def explode(*_args: object, **_kwargs: object) -> None:
        msg = "disk full"
        raise OSError(msg)

    monkeypatch.setattr("flowmarshal.storage.atomic_file.os.fsync", explode)

    with pytest.raises(OSError, match="disk full"):
        write_text_atomic(target, "nuevo\n")

    assert target.read_text(encoding="utf-8") == "original\n"
    assert len(list(path_with_spaces.iterdir())) == 1, "the temporary must be cleaned up"


# --------------------------------------------------------------------------- #
# Layout
# --------------------------------------------------------------------------- #


def test_task_paths(path_with_spaces: Path) -> None:
    layout = StorageLayout(root=path_with_spaces / "FlowMarshal")

    paths = layout.task("FM-20260806-A1B2C3D4")

    assert paths.root == layout.tasks_dir / "FM-20260806-A1B2C3D4"
    assert paths.task_file.name == "task.yaml"
    assert paths.state_file.name == "state.yaml"
    assert paths.events_file.name == "events.jsonl"
    assert paths.checkpoints_dir.name == "checkpoints"
    assert paths.logs_dir.name == "logs"
    assert paths.prompts_dir.name == "prompts"


@pytest.mark.parametrize(
    "value",
    ["../../escape", "FM-2026-XX", "", "fm-20260806-a1b2c3d4", "FM-20260806-A1B2C3D4/../x"],
)
def test_malformed_task_ids_are_refused(path_with_spaces: Path, value: str) -> None:
    layout = StorageLayout(root=path_with_spaces)

    with pytest.raises(InvalidIdentifierError) as excinfo:
        layout.task(value)

    assert "FM-YYYYMMDD-XXXXXXXX" in str(excinfo.value)


def test_malformed_checkpoint_ids_are_refused(path_with_spaces: Path) -> None:
    paths = StorageLayout(root=path_with_spaces).task("FM-20260806-A1B2C3D4")

    with pytest.raises(InvalidIdentifierError):
        paths.checkpoint_dir("../secrets")


def test_task_ids_ignores_unrelated_directories(path_with_spaces: Path) -> None:
    layout = StorageLayout(root=path_with_spaces / "FlowMarshal")
    layout.tasks_dir.mkdir(parents=True)
    (layout.tasks_dir / "FM-20260806-A1B2C3D4").mkdir()
    (layout.tasks_dir / "FM-20260806-Z9Y8X7W6").mkdir()
    (layout.tasks_dir / "notas personales").mkdir()
    (layout.tasks_dir / "readme.txt").write_text("x", encoding="utf-8")

    assert layout.task_ids() == ("FM-20260806-A1B2C3D4", "FM-20260806-Z9Y8X7W6")


def test_task_ids_on_a_missing_root(path_with_spaces: Path) -> None:
    assert StorageLayout(root=path_with_spaces / "absent").task_ids() == ()


def test_is_task_id() -> None:
    assert is_task_id("FM-20260806-A1B2C3D4")
    assert not is_task_id("ASG-A1B2C3D4")


def test_prompt_filenames_are_sanitised(path_with_spaces: Path) -> None:
    paths = StorageLayout(root=path_with_spaces).task("FM-20260806-A1B2C3D4")

    target = paths.prompt_file("../../evil id")

    assert target.parent == paths.prompts_dir
    assert ".." not in target.name


# --------------------------------------------------------------------------- #
# Ids and clock
# --------------------------------------------------------------------------- #


def test_task_ids_carry_the_creation_date() -> None:
    generator = SecretsIdGenerator()

    task_id = generator.new_task_id(datetime(2026, 8, 6, tzinfo=UTC))

    assert task_id.startswith("FM-20260806-")
    assert is_task_id(task_id)


def test_random_ids_do_not_repeat() -> None:
    generator = SecretsIdGenerator()

    produced = {generator.new_assignment_id() for _ in range(500)}

    assert len(produced) == 500


def test_ids_avoid_ambiguous_characters() -> None:
    generator = SecretsIdGenerator()

    tokens = "".join(generator.token() for _ in range(200))

    assert not set(tokens) & set("ILOU"), "confusable characters must not appear"


def test_sequential_ids_are_deterministic() -> None:
    generator = SequentialIdGenerator()

    assert generator.new_assignment_id() == "ASG-00000001"
    assert generator.new_checkpoint_id() == "CP-00000002"
    assert generator.new_execution_id() == "EXEC-00000003"
    assert generator.new_task_id(datetime(2026, 8, 6, tzinfo=UTC)) == "FM-20260806-00000004"


def test_event_ids_are_unique() -> None:
    generator = SequentialIdGenerator()

    assert generator.new_event_id() != generator.new_event_id()


def test_the_system_clock_is_utc_aware() -> None:
    now = SystemClock().now()

    assert now.tzinfo is not None
    assert now.utcoffset() == timedelta(0)


def test_the_fixed_clock_advances_predictably() -> None:
    clock = FixedClock(datetime(2026, 8, 6, 11, 0, tzinfo=UTC))

    assert clock.now() == datetime(2026, 8, 6, 11, 0, 0, tzinfo=UTC)
    assert clock.now() == datetime(2026, 8, 6, 11, 0, 1, tzinfo=UTC)
    assert clock.peek() == datetime(2026, 8, 6, 11, 0, 2, tzinfo=UTC)


def test_a_frozen_clock_never_moves() -> None:
    clock = FixedClock(datetime(2026, 8, 6, 11, 0, tzinfo=UTC), step=timedelta(0))

    assert clock.now() == clock.now()


def test_a_naive_start_is_refused() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        FixedClock(datetime(2026, 8, 6, 11, 0))


def test_timestamps_render_with_a_z() -> None:
    assert to_iso_z(datetime(2026, 8, 6, 11, 0, tzinfo=UTC)) == "2026-08-06T11:00:00Z"
