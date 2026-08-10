"""Persistence for executions: ``runs/EXEC-XXXXXXXX/``.

Two kinds of file with two different needs, so two different mechanisms:

* ``execution.yaml`` and ``result.yaml`` are **documents**. They are replaced
  atomically, so a reader sees the previous version or the new one.
* ``stdout.log``, ``stderr.log`` and ``events.jsonl`` are **streams**. They are
  appended to while the agent works, because a log you can only read after the
  process ends is not much of a log.

Streams are capped. Past the cap the writer stops and leaves an explicit marker,
rather than silently dropping lines or filling the disk with an agent stuck in a
loop.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from types import TracebackType
from typing import Any, Self, TextIO

import yaml
from pydantic import ValidationError

from flowmarshal.domain.agent_events import AgentStreamEvent
from flowmarshal.domain.redaction import RedactionPolicy
from flowmarshal.domain.runs import ExecutionRecord
from flowmarshal.errors import ExecutionError
from flowmarshal.storage.atomic_file import write_yaml_atomic
from flowmarshal.storage.layout import StorageLayout

__all__ = [
    "TRUNCATION_MARKER",
    "ExecutionLogWriter",
    "ExecutionRepository",
    "FileSystemExecutionRepository",
]

logger = logging.getLogger(__name__)

#: Written once when a stream hits its cap. Greppable on purpose.
TRUNCATION_MARKER = "... [FlowMarshal truncated this stream at {limit} bytes]"


class ExecutionLogWriter:
    """Open handles for one execution's streams.

    Not a context manager by accident: an agent run can be interrupted, and the
    handles must be closed on the way out even when the process was killed.
    """

    __slots__ = (
        "_events",
        "_events_written",
        "_limit",
        "_policy",
        "_stderr",
        "_stderr_bytes",
        "_stderr_truncated",
        "_stdout",
        "_stdout_bytes",
        "_stdout_truncated",
    )

    def __init__(
        self,
        *,
        stdout: TextIO,
        stderr: TextIO,
        events: TextIO,
        limit_bytes: int,
        policy: RedactionPolicy,
    ) -> None:
        self._stdout = stdout
        self._stderr = stderr
        self._events = events
        self._limit = limit_bytes
        self._policy = policy
        self._stdout_bytes = 0
        self._stderr_bytes = 0
        self._events_written = 0
        self._stdout_truncated = False
        self._stderr_truncated = False

    def write_stdout(self, line: str) -> None:
        """Append one redacted line of standard output."""
        self._stdout_bytes, self._stdout_truncated = self._write(
            self._stdout, line, self._stdout_bytes, self._stdout_truncated
        )

    def write_stderr(self, line: str) -> None:
        """Append one redacted line of standard error."""
        self._stderr_bytes, self._stderr_truncated = self._write(
            self._stderr, line, self._stderr_bytes, self._stderr_truncated
        )

    def write_event(self, event: AgentStreamEvent) -> None:
        """Append one normalised provider event as JSON.

        This is the *execution's* event log, not the task's: a task's history
        records lifecycle, and would be unreadable with a line per token.
        """
        if self._events_written >= _MAX_EVENTS:
            return
        payload = event.model_dump(mode="json", exclude_none=True)
        payload["text"] = self._policy.redact_text(str(payload.get("text", "")))
        self._events.write(_compact_json(payload) + "\n")
        self._events_written += 1

    @property
    def stdout_truncated(self) -> bool:
        """True when standard output hit the cap."""
        return self._stdout_truncated

    @property
    def stderr_truncated(self) -> bool:
        """True when standard error hit the cap."""
        return self._stderr_truncated

    @property
    def event_count(self) -> int:
        """How many provider events were written."""
        return self._events_written

    def close(self) -> None:
        """Flush and close every handle, tolerating one already being closed."""
        for handle in (self._stdout, self._stderr, self._events):
            try:
                handle.flush()
                handle.close()
            except (OSError, ValueError):  # pragma: no cover - best effort
                logger.debug("Could not close an execution log handle", exc_info=True)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def _write(self, handle: TextIO, line: str, written: int, truncated: bool) -> tuple[int, bool]:
        if truncated:
            return written, truncated

        redacted = self._policy.redact_text(line)
        size = len(redacted.encode("utf-8")) + 1
        if written + size > self._limit:
            handle.write(TRUNCATION_MARKER.format(limit=self._limit) + "\n")
            handle.flush()
            return written, True

        handle.write(redacted + "\n")
        return written + size, False


#: An agent in a loop can emit events forever. The cap keeps one run's event log
#: readable; the raw streams still hold everything up to their own limit.
_MAX_EVENTS = 20_000


class ExecutionRepository:
    """Stores executions. Abstract so services never touch YAML."""

    __slots__ = ()

    async def save(self, record: ExecutionRecord) -> Path:
        """Write or replace ``execution.yaml`` atomically."""
        raise NotImplementedError

    async def save_result(self, execution_id: str, task_id: str, result: dict[str, Any]) -> Path:
        """Write ``result.yaml``: the parsed outcome and the agent's own report."""
        raise NotImplementedError

    async def load(self, task_id: str, execution_id: str) -> ExecutionRecord:
        """Read one execution record."""
        raise NotImplementedError

    async def list_records(self, task_id: str) -> tuple[ExecutionRecord, ...]:
        """Every readable execution of a task, oldest first."""
        raise NotImplementedError

    def open_logs(
        self, task_id: str, execution_id: str, *, limit_bytes: int, policy: RedactionPolicy
    ) -> ExecutionLogWriter:
        """Open the stream handles for one execution."""
        raise NotImplementedError

    def run_directory(self, task_id: str, execution_id: str) -> Path:
        """Where one execution's files live."""
        raise NotImplementedError

    async def read_stream(
        self, task_id: str, execution_id: str, stream: str, *, limit: int | None = None
    ) -> tuple[str, ...]:
        """Read back the tail of one stream."""
        raise NotImplementedError


class FileSystemExecutionRepository(ExecutionRepository):
    """The on-disk implementation, under ``<task>/runs/<execution-id>/``."""

    __slots__ = ("_layout",)

    def __init__(self, layout: StorageLayout) -> None:
        self._layout = layout

    def run_directory(self, task_id: str, execution_id: str) -> Path:
        return self._layout.task(task_id).run_dir(execution_id)

    async def save(self, record: ExecutionRecord) -> Path:
        paths = self._layout.task(record.task_id)
        target = paths.execution_file(record.execution_id)
        await asyncio.to_thread(
            paths.run_dir(record.execution_id).mkdir, parents=True, exist_ok=True
        )
        await asyncio.to_thread(write_yaml_atomic, target, record.model_dump(mode="json"))
        return target

    async def save_result(self, execution_id: str, task_id: str, result: dict[str, Any]) -> Path:
        paths = self._layout.task(task_id)
        target = paths.execution_result_file(execution_id)
        await asyncio.to_thread(paths.run_dir(execution_id).mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(write_yaml_atomic, target, result)
        return target

    async def load(self, task_id: str, execution_id: str) -> ExecutionRecord:
        path = self._layout.task(task_id).execution_file(execution_id)
        if not await asyncio.to_thread(path.is_file):
            raise ExecutionError(f"Execution {execution_id} has no record at {path}.")

        payload = await asyncio.to_thread(_read_mapping, path)
        try:
            return ExecutionRecord.model_validate(payload)
        except ValidationError as exc:
            raise ExecutionError(f"{path} is not a valid execution record: {exc}") from exc

    async def list_records(self, task_id: str) -> tuple[ExecutionRecord, ...]:
        paths = self._layout.task(task_id)
        identifiers = await asyncio.to_thread(paths.execution_ids)

        records: list[ExecutionRecord] = []
        for execution_id in identifiers:
            try:
                records.append(await self.load(task_id, execution_id))
            except ExecutionError:
                # One unreadable record must not hide the others: the command
                # that lists executions is often the one used to investigate.
                logger.warning("Skipping unreadable execution %s", execution_id, exc_info=True)
        return tuple(sorted(records, key=lambda item: item.started_at))

    def open_logs(
        self, task_id: str, execution_id: str, *, limit_bytes: int, policy: RedactionPolicy
    ) -> ExecutionLogWriter:
        paths = self._layout.task(task_id)
        paths.run_dir(execution_id).mkdir(parents=True, exist_ok=True)
        return ExecutionLogWriter(
            stdout=paths.execution_stdout_file(execution_id).open(
                "a", encoding="utf-8", errors="replace"
            ),
            stderr=paths.execution_stderr_file(execution_id).open(
                "a", encoding="utf-8", errors="replace"
            ),
            events=paths.execution_events_file(execution_id).open(
                "a", encoding="utf-8", errors="replace"
            ),
            limit_bytes=limit_bytes,
            policy=policy,
        )

    async def read_stream(
        self, task_id: str, execution_id: str, stream: str, *, limit: int | None = None
    ) -> tuple[str, ...]:
        paths = self._layout.task(task_id)
        files = {
            "stdout": paths.execution_stdout_file,
            "stderr": paths.execution_stderr_file,
            "events": paths.execution_events_file,
        }
        resolve = files.get(stream)
        if resolve is None:
            raise ExecutionError(
                f"Unknown stream {stream!r}. Available: {', '.join(sorted(files))}."
            )

        path = resolve(execution_id)
        if not await asyncio.to_thread(path.is_file):
            return ()

        text = await asyncio.to_thread(path.read_text, "utf-8", "replace")
        lines = tuple(text.splitlines())
        return lines[-limit:] if limit else lines


def _read_mapping(path: Path) -> dict[str, Any]:
    try:
        parsed: object = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ExecutionError(f"{path} could not be read: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ExecutionError(f"{path} must contain a YAML mapping.")
    return {str(key): value for key, value in parsed.items()}


def _compact_json(payload: dict[str, Any]) -> str:
    import json

    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
