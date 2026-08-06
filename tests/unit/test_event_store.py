"""The append-only event log: ordering, durability and corruption detection."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from flowmarshal.domain.events import (
    ActorType,
    AssignmentStartedPayload,
    EventActor,
    EventType,
    TaskCreatedEvent,
    TaskCreatedPayload,
    TaskEventFactory,
)
from flowmarshal.errors import (
    CorruptEventLogError,
    EventSequenceError,
    EventTaskMismatchError,
    EventTooLargeError,
    UnsupportedEventSchemaError,
)
from flowmarshal.storage.event_store import JsonlEventStore
from flowmarshal.storage.layout import StorageLayout

TASK_A = "FM-20260806-00000001"
TASK_B = "FM-20260806-00000002"


@pytest.fixture
def factory(fixed_clock, sequential_ids) -> TaskEventFactory:
    return TaskEventFactory(fixed_clock, sequential_ids)


def created_payload() -> TaskCreatedPayload:
    return TaskCreatedPayload(title="Gestion de devoluciones", repository_root=Path("C:\\repo"))


def started_payload(index: int) -> AssignmentStartedPayload:
    return AssignmentStartedPayload(
        assignment_id=f"ASG-{index:08d}",
        agent_id="fake",
        execution_id=f"EXE-{index:08d}",
    )


async def seed(store: JsonlEventStore, factory: TaskEventFactory, task_id: str) -> None:
    await store.append(task_id, factory.task_created(task_id, created_payload()))


def log_path(layout: StorageLayout, task_id: str) -> Path:
    return layout.task(task_id).events_file


# --------------------------------------------------------------------------- #
# Appending and reading
# --------------------------------------------------------------------------- #


async def test_appends_one_event(event_store, factory, storage_layout) -> None:
    event = await event_store.append(TASK_A, factory.task_created(TASK_A, created_payload()))

    assert event.sequence == 1
    assert event.task_id == TASK_A
    assert event.event_type is EventType.TASK_CREATED
    assert log_path(storage_layout, TASK_A).is_file()


async def test_reads_events_back_in_order(event_store, factory) -> None:
    await seed(event_store, factory, TASK_A)
    for index in range(1, 4):
        await event_store.append(TASK_A, factory.assignment_started(TASK_A, started_payload(index)))

    events = await event_store.read(TASK_A)

    assert [item.sequence for item in events] == [1, 2, 3, 4]
    assert events[0].event_type is EventType.TASK_CREATED
    assert all(item.task_id == TASK_A for item in events)


async def test_reading_a_missing_log_is_empty(event_store) -> None:
    assert await event_store.read(TASK_A) == ()
    assert await event_store.last_sequence(TASK_A) == 0


async def test_every_line_is_compact_json_with_a_trailing_newline(
    event_store, factory, storage_layout
) -> None:
    await seed(event_store, factory, TASK_A)
    await event_store.append(TASK_A, factory.assignment_started(TASK_A, started_payload(1)))

    raw = log_path(storage_layout, TASK_A).read_bytes()

    assert raw.endswith(b"\n")
    lines = raw.decode("utf-8").splitlines()
    assert len(lines) == 2
    for line in lines:
        assert ", " not in line, "JSON should be compact"
        json.loads(line)


async def test_timestamps_are_serialised_as_utc_with_a_z(
    event_store, factory, storage_layout
) -> None:
    await seed(event_store, factory, TASK_A)

    payload = json.loads(log_path(storage_layout, TASK_A).read_text(encoding="utf-8"))

    assert payload["occurred_at"].endswith("Z")
    assert payload["schema_version"] == 1
    assert payload["actor"] == {"type": "USER", "id": "local-user"}


async def test_two_tasks_keep_independent_sequences(event_store, factory) -> None:
    await seed(event_store, factory, TASK_A)
    await seed(event_store, factory, TASK_B)
    await event_store.append(TASK_A, factory.assignment_started(TASK_A, started_payload(1)))

    assert await event_store.last_sequence(TASK_A) == 2
    assert await event_store.last_sequence(TASK_B) == 1
    assert len(await event_store.read(TASK_B)) == 1


async def test_a_second_store_resumes_the_sequence(event_store, factory, storage_layout) -> None:
    """Sequences survive process restarts because they are read from the file."""
    await seed(event_store, factory, TASK_A)
    await event_store.append(TASK_A, factory.assignment_started(TASK_A, started_payload(1)))

    fresh = JsonlEventStore(storage_layout)
    event = await fresh.append(TASK_A, factory.assignment_started(TASK_A, started_payload(2)))

    assert event.sequence == 3


async def test_an_oversized_event_is_refused(storage_layout, factory) -> None:
    store = JsonlEventStore(storage_layout, max_event_bytes=256)

    with pytest.raises(EventTooLargeError) as excinfo:
        await store.append(
            TASK_A,
            factory.task_created(
                TASK_A,
                TaskCreatedPayload(
                    title="x" * 1000,
                    repository_root=Path("C:\\repo"),
                ),
            ),
        )

    assert "256 bytes" in str(excinfo.value)
    assert not log_path(storage_layout, TASK_A).is_file(), "nothing should have been written"


async def test_a_builder_that_ignores_the_sequence_is_rejected(event_store, fixed_clock) -> None:
    def rogue(_sequence: int) -> TaskCreatedEvent:
        return TaskCreatedEvent(
            sequence=99,
            event_id="e1",
            task_id=TASK_A,
            occurred_at=fixed_clock.now(),
            actor=EventActor(type=ActorType.USER, id="local-user"),
            payload=created_payload(),
        )

    with pytest.raises(ValueError, match="sequence 99"):
        await event_store.append(TASK_A, rogue)


# --------------------------------------------------------------------------- #
# Concurrency
# --------------------------------------------------------------------------- #


async def test_concurrent_appends_produce_a_contiguous_log(event_store, factory) -> None:
    """50 coroutines x 20 events must yield exactly 1000 contiguous events."""
    coroutine_count = 50
    per_coroutine = 20
    expected = coroutine_count * per_coroutine

    async def writer(worker: int) -> None:
        for index in range(per_coroutine):
            await event_store.append(
                TASK_A,
                factory.assignment_started(TASK_A, started_payload(worker * 1000 + index)),
            )

    await asyncio.gather(*(writer(worker) for worker in range(coroutine_count)))

    events = await event_store.read(TASK_A)
    sequences = [item.sequence for item in events]

    assert len(events) == expected
    assert sequences == list(range(1, expected + 1))
    assert len(set(sequences)) == expected


async def test_concurrent_appends_never_interleave_lines(
    event_store, factory, storage_layout
) -> None:
    async def writer(worker: int) -> None:
        for index in range(20):
            await event_store.append(
                TASK_A,
                factory.assignment_started(TASK_A, started_payload(worker * 1000 + index)),
            )

    await asyncio.gather(*(writer(worker) for worker in range(50)))

    raw = log_path(storage_layout, TASK_A).read_bytes().decode("utf-8")
    lines = raw.splitlines()

    assert len(lines) == 1000
    for line in lines:
        json.loads(line)  # every line is independently valid


async def test_locks_are_per_task_not_global(storage_layout, factory) -> None:
    """Two tasks must not serialise behind one another."""
    store = JsonlEventStore(storage_layout)

    async def writer(task_id: str) -> None:
        await store.append(task_id, factory.task_created(task_id, created_payload()))
        for index in range(10):
            await store.append(task_id, factory.assignment_started(task_id, started_payload(index)))

    await asyncio.gather(writer(TASK_A), writer(TASK_B))

    for task_id in (TASK_A, TASK_B):
        events = await store.read(task_id)
        assert [item.sequence for item in events] == list(range(1, 12))
        assert all(item.task_id == task_id for item in events)


# --------------------------------------------------------------------------- #
# Corruption detection
# --------------------------------------------------------------------------- #


async def append_raw(storage_layout: StorageLayout, task_id: str, line: str) -> None:
    path = log_path(storage_layout, task_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="") as handle:
        handle.write(line)


async def test_a_corrupt_line_names_its_line_number(event_store, factory, storage_layout) -> None:
    await seed(event_store, factory, TASK_A)
    await append_raw(storage_layout, TASK_A, "this is not json\n")

    with pytest.raises(CorruptEventLogError) as excinfo:
        await event_store.read(TASK_A)

    message = str(excinfo.value)
    assert "line 2" in message
    assert "not valid JSON" in message
    assert "never repaired automatically" in message


async def test_a_truncated_final_line_is_detected(event_store, factory, storage_layout) -> None:
    await seed(event_store, factory, TASK_A)
    await append_raw(storage_layout, TASK_A, '{"schema_version": 1, "sequ')

    with pytest.raises(CorruptEventLogError) as excinfo:
        await event_store.read(TASK_A)

    assert "truncated" in str(excinfo.value)


async def test_a_blank_line_is_corruption(event_store, factory, storage_layout) -> None:
    await seed(event_store, factory, TASK_A)
    await append_raw(storage_layout, TASK_A, "\n")

    with pytest.raises(CorruptEventLogError, match="blank line"):
        await event_store.read(TASK_A)


async def test_a_duplicated_sequence_is_detected(event_store, factory, storage_layout) -> None:
    await seed(event_store, factory, TASK_A)
    duplicate = log_path(storage_layout, TASK_A).read_text(encoding="utf-8")
    await append_raw(storage_layout, TASK_A, duplicate)

    with pytest.raises(EventSequenceError) as excinfo:
        await event_store.read(TASK_A)

    assert "duplicated sequence" in str(excinfo.value)


async def test_a_sequence_gap_is_detected(event_store, factory, storage_layout) -> None:
    await seed(event_store, factory, TASK_A)
    payload = json.loads(log_path(storage_layout, TASK_A).read_text(encoding="utf-8"))
    payload["sequence"] = 5
    await append_raw(storage_layout, TASK_A, json.dumps(payload) + "\n")

    with pytest.raises(EventSequenceError) as excinfo:
        await event_store.read(TASK_A)

    assert "gap in the sequence" in str(excinfo.value)
    assert "3 event(s) missing" in str(excinfo.value)


async def test_an_event_from_another_task_is_detected(event_store, factory, storage_layout) -> None:
    await seed(event_store, factory, TASK_A)
    payload = json.loads(log_path(storage_layout, TASK_A).read_text(encoding="utf-8"))
    payload["sequence"] = 2
    payload["task_id"] = TASK_B
    await append_raw(storage_layout, TASK_A, json.dumps(payload) + "\n")

    with pytest.raises(EventTaskMismatchError) as excinfo:
        await event_store.read(TASK_A)

    assert TASK_B in str(excinfo.value)
    assert "mixed into one file" in str(excinfo.value)


async def test_an_unknown_schema_version_is_refused(event_store, factory, storage_layout) -> None:
    await seed(event_store, factory, TASK_A)
    payload = json.loads(log_path(storage_layout, TASK_A).read_text(encoding="utf-8"))
    payload["sequence"] = 2
    payload["schema_version"] = 99
    await append_raw(storage_layout, TASK_A, json.dumps(payload) + "\n")

    with pytest.raises(UnsupportedEventSchemaError) as excinfo:
        await event_store.read(TASK_A)

    assert "99" in str(excinfo.value)
    assert "Upgrade FlowMarshal" in str(excinfo.value)


async def test_an_invalid_payload_is_reported_as_corruption(
    event_store, factory, storage_layout
) -> None:
    await seed(event_store, factory, TASK_A)
    payload = json.loads(log_path(storage_layout, TASK_A).read_text(encoding="utf-8"))
    payload["sequence"] = 2
    payload["event_type"] = "ASSIGNMENT_STARTED"
    payload["payload"] = {"assignment_id": "ASG-1"}  # missing agent_id and execution_id
    await append_raw(storage_layout, TASK_A, json.dumps(payload) + "\n")

    with pytest.raises(CorruptEventLogError) as excinfo:
        await event_store.read(TASK_A)

    assert "agent_id" in str(excinfo.value)


async def test_a_json_array_line_is_refused(event_store, factory, storage_layout) -> None:
    await seed(event_store, factory, TASK_A)
    await append_raw(storage_layout, TASK_A, "[1, 2, 3]\n")

    with pytest.raises(CorruptEventLogError, match="expected a JSON object"):
        await event_store.read(TASK_A)


async def test_non_utf8_bytes_are_reported(event_store, factory, storage_layout) -> None:
    await seed(event_store, factory, TASK_A)
    path = log_path(storage_layout, TASK_A)
    with path.open("ab") as handle:
        handle.write(b"\xff\xfe not utf-8\n")

    with pytest.raises(CorruptEventLogError, match="not valid UTF-8"):
        await event_store.read(TASK_A)
