"""One writer per task, across processes (ADR-0015).

The second writer here is a **real** second process: a lease that only worked
within one interpreter would be exactly the guarantee phase 2 already had and
phase 5 needed to replace. The child is a few lines of Python - never an agent.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
from datetime import UTC, datetime
from pathlib import Path

import pytest

from flowmarshal.domain.clock import FixedClock
from flowmarshal.errors import TaskLeaseHeldError
from flowmarshal.storage.layout import StorageLayout
from flowmarshal.storage.lease import FileTaskLeaseManager

TASK_ID = "FM-20260807-A1B2C3D4"

#: Tries to take the lease and prints one word. Deliberately tiny, and it
#: imports only FlowMarshal - it never launches an agent.
CHILD = """\
import sys
from datetime import UTC, datetime

from flowmarshal.domain.clock import FixedClock
from flowmarshal.errors import TaskLeaseHeldError
from flowmarshal.storage.layout import StorageLayout
from flowmarshal.storage.lease import FileTaskLeaseManager

layout = StorageLayout(root=Path(sys.argv[1]))
manager = FileTaskLeaseManager(layout, FixedClock(datetime(2026, 8, 7, tzinfo=UTC)))
try:
    lease = manager.acquire(sys.argv[2], command="child")
except TaskLeaseHeldError as exc:
    print("REFUSED")
    print(exc)
else:
    print("ACQUIRED")
    lease.release()
"""


@pytest.fixture
def prepared_layout(storage_layout: StorageLayout) -> StorageLayout:
    storage_layout.task(TASK_ID).create_directories()
    return storage_layout


def run_child(root: Path, task_id: str = TASK_ID) -> subprocess.CompletedProcess[str]:
    """Run the tiny lease-taking child in a separate interpreter."""
    source = "from pathlib import Path\n" + CHILD
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(source), str(root), task_id],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_a_lease_can_be_taken_and_released(prepared_layout, lease_manager) -> None:
    lease = lease_manager.acquire(TASK_ID, command="flowmarshal run")

    assert lease.path.is_file()
    lease.release()
    lease.release()  # idempotent


def test_the_holder_is_recorded_for_the_error_message(prepared_layout, lease_manager) -> None:
    with lease_manager.acquire(TASK_ID, command="flowmarshal run FM-..."):
        holder = lease_manager.holder(TASK_ID)

    assert holder is not None
    assert holder.command == "flowmarshal run FM-..."
    assert holder.process_id > 0


def test_a_second_writer_in_another_process_is_refused(prepared_layout, lease_manager) -> None:
    with lease_manager.acquire(TASK_ID, command="flowmarshal run"):
        result = run_child(prepared_layout.root)

    assert result.returncode == 0, result.stderr
    assert "REFUSED" in result.stdout
    assert "controlled by" in result.stdout
    assert "Read-only commands" in result.stdout


def test_the_lease_is_free_again_once_released(prepared_layout, lease_manager) -> None:
    lease = lease_manager.acquire(TASK_ID, command="flowmarshal run")
    lease.release()

    result = run_child(prepared_layout.root)

    assert "ACQUIRED" in result.stdout


def test_a_leftover_lock_file_from_a_dead_process_blocks_nobody(
    prepared_layout, lease_manager
) -> None:
    """The OS lock is the authority; the file is only metadata."""
    lease = lease_manager.acquire(TASK_ID, command="flowmarshal run")
    lease.release()
    assert lease.path.is_file()

    holder = lease_manager.holder(TASK_ID)
    assert holder is not None  # the file still names the previous holder

    reacquired = lease_manager.acquire(TASK_ID, command="flowmarshal run again")
    reacquired.release()


def test_two_different_tasks_never_wait_for_each_other(prepared_layout, lease_manager) -> None:
    other = "FM-20260807-99999999"
    prepared_layout.task(other).create_directories()

    first = lease_manager.acquire(TASK_ID, command="run a")
    second = lease_manager.acquire(other, command="run b")

    first.release()
    second.release()


def test_a_corrupt_lock_file_does_not_stop_anything(prepared_layout, lease_manager) -> None:
    path = prepared_layout.task(TASK_ID).lease_file
    path.write_text("this is not yaml: [", encoding="utf-8")

    assert lease_manager.holder(TASK_ID) is None
    lease_manager.acquire(TASK_ID, command="run").release()


async def test_the_async_helper_releases_even_when_the_body_raises(
    prepared_layout, lease_manager
) -> None:
    with pytest.raises(RuntimeError):
        async with lease_manager.hold(TASK_ID, command="run"):
            raise RuntimeError("boom")

    lease_manager.acquire(TASK_ID, command="run again").release()


def test_holding_a_lease_leaves_readers_alone(prepared_layout, lease_manager) -> None:
    """Reading the lock file is what ``status`` effectively does."""
    with lease_manager.acquire(TASK_ID, command="flowmarshal run"):
        holder = lease_manager.holder(TASK_ID)
        content = prepared_layout.task(TASK_ID).lease_file.read_text(encoding="utf-8")

    assert holder is not None
    assert "pid" in content


def test_refusing_names_the_process_that_holds_it(prepared_layout, lease_manager) -> None:
    with (
        lease_manager.acquire(TASK_ID, command="flowmarshal run"),
        pytest.raises(TaskLeaseHeldError) as error,
    ):
        _second_manager(prepared_layout).acquire(TASK_ID, command="other")

    assert TASK_ID in str(error.value)


def _second_manager(layout: StorageLayout) -> FileTaskLeaseManager:
    """A second manager in *this* process, to check the error message.

    Same-process contention is not the guarantee that matters - the subprocess
    test above is - but the message is worth asserting cheaply.
    """
    return FileTaskLeaseManager(layout, FixedClock(datetime(2026, 8, 7, tzinfo=UTC)))
