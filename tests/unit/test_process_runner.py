"""``AsyncioProcessRunner`` against real short-lived processes.

The child is always the running interpreter, never an agent CLI, so the suite
stays hermetic and consumes no quota.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import psutil
import pytest
from pydantic import ValidationError

from flowmarshal.domain.process import ProcessOutcome, ProcessRequest
from flowmarshal.processes.asyncio_runner import AsyncioProcessRunner

windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows-specific behaviour")


@pytest.fixture
def runner() -> AsyncioProcessRunner:
    return AsyncioProcessRunner(kill_grace_seconds=0.5)


def python(*code: str) -> list[str]:
    """Build an argument list running ``code`` in the current interpreter."""
    return [sys.executable, "-c", "; ".join(code)]


async def test_captures_stdout(runner: AsyncioProcessRunner) -> None:
    result = await runner.run(ProcessRequest(command=python("print('hello flowmarshal')")))

    assert result.outcome is ProcessOutcome.COMPLETED
    assert result.succeeded
    assert result.exit_code == 0
    assert "hello flowmarshal" in result.stdout
    assert result.stderr == ""


async def test_captures_stderr(runner: AsyncioProcessRunner) -> None:
    result = await runner.run(
        ProcessRequest(command=python("import sys", "print('boom', file=sys.stderr)"))
    )

    assert result.outcome is ProcessOutcome.COMPLETED
    assert "boom" in result.stderr
    assert result.first_stderr_line() == "boom"


async def test_reports_a_non_zero_exit_code(runner: AsyncioProcessRunner) -> None:
    result = await runner.run(ProcessRequest(command=python("raise SystemExit(3)")))

    assert result.outcome is ProcessOutcome.COMPLETED
    assert result.exit_code == 3
    assert not result.succeeded


async def test_missing_executable_is_a_result_not_an_exception(
    runner: AsyncioProcessRunner,
) -> None:
    result = await runner.run(ProcessRequest(command=["flowmarshal-nonexistent-tool", "--version"]))

    assert result.outcome is ProcessOutcome.NOT_FOUND
    assert result.exit_code is None
    assert "not found on PATH" in result.detail


async def test_timeout_terminates_the_process(runner: AsyncioProcessRunner) -> None:
    result = await runner.run(
        ProcessRequest(
            command=python("import time", "time.sleep(60)"),
            timeout_seconds=1.0,
        )
    )

    assert result.outcome is ProcessOutcome.TIMED_OUT
    assert not result.succeeded
    assert "Timed out after 1s" in result.detail


async def test_timeout_keeps_the_output_produced_before_it(runner: AsyncioProcessRunner) -> None:
    result = await runner.run(
        ProcessRequest(
            command=python(
                "import sys, time",
                "print('partial', flush=True)",
                "sys.stdout.flush()",
                "time.sleep(60)",
            ),
            timeout_seconds=1.5,
        )
    )

    assert result.outcome is ProcessOutcome.TIMED_OUT
    assert "partial" in result.stdout


async def test_cancellation_terminates_the_process_tree(tmp_path: Path) -> None:
    runner = AsyncioProcessRunner(kill_grace_seconds=0.5)
    marker = tmp_path / "started.txt"
    script = f"import pathlib, time; pathlib.Path(r'{marker}').write_text('up'); time.sleep(60)"

    known = {child.pid for child in psutil.Process().children(recursive=True)}
    task = asyncio.create_task(
        runner.run(ProcessRequest(command=[sys.executable, "-c", script], timeout_seconds=None))
    )

    for _ in range(200):
        if marker.exists():
            break
        await asyncio.sleep(0.05)
    assert marker.exists(), "child process never started"

    spawned = [
        child for child in psutil.Process().children(recursive=True) if child.pid not in known
    ]
    assert spawned, "no new child process was observed"

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    _, alive = psutil.wait_procs(spawned, timeout=10)
    assert not alive, "cancellation left processes running"


async def test_runs_in_the_requested_working_directory(
    runner: AsyncioProcessRunner, path_with_spaces: Path
) -> None:
    result = await runner.run(
        ProcessRequest(
            command=python("import pathlib", "print(pathlib.Path.cwd())"),
            cwd=path_with_spaces,
        )
    )

    assert result.succeeded
    assert result.first_stdout_line() == str(path_with_spaces)


async def test_extra_environment_variables_reach_the_child(
    runner: AsyncioProcessRunner,
) -> None:
    result = await runner.run(
        ProcessRequest(
            command=python("import os", "print(os.environ['FLOWMARSHAL_TEST_TOKEN'])"),
            env={"FLOWMARSHAL_TEST_TOKEN": "value-with space"},
        )
    )

    assert result.succeeded
    assert result.first_stdout_line() == "value-with space"


async def test_arguments_with_spaces_are_passed_verbatim(runner: AsyncioProcessRunner) -> None:
    """No shell is involved, so nothing needs quoting and nothing gets split."""
    result = await runner.run(
        ProcessRequest(
            command=[sys.executable, "-c", "import sys; print(sys.argv[1])", "C:\\Program Files\\x"]
        )
    )

    assert result.succeeded
    assert result.first_stdout_line() == "C:\\Program Files\\x"


async def test_decodes_non_ascii_output(runner: AsyncioProcessRunner) -> None:
    result = await runner.run(
        ProcessRequest(
            command=python("print('cañón integración')"),
            env={"PYTHONIOENCODING": "utf-8"},
        )
    )

    assert result.succeeded
    assert "cañón integración" in result.stdout


@windows_only
async def test_runs_a_cmd_script_from_a_path_with_spaces(
    runner: AsyncioProcessRunner, path_with_spaces: Path, monkeypatch
) -> None:
    """The ``npm.cmd`` / ``mvnw.cmd`` case, end to end."""
    script = path_with_spaces / "show version.cmd"
    script.write_text("@echo off\r\necho flowmarshal-batch-ok\r\n", encoding="ascii")
    monkeypatch.setenv("PATH", str(path_with_spaces))

    result = await runner.run(ProcessRequest(command=["show version"]))

    assert result.succeeded, result.stderr or result.detail
    assert "flowmarshal-batch-ok" in result.stdout


def test_request_rejects_an_empty_command() -> None:
    with pytest.raises(ValidationError):
        ProcessRequest(command=[])


def test_request_rejects_a_blank_executable() -> None:
    with pytest.raises(ValidationError):
        ProcessRequest(command=["   ", "status"])


def test_request_rejects_a_non_positive_timeout() -> None:
    with pytest.raises(ValidationError):
        ProcessRequest(command=["git"], timeout_seconds=0)
