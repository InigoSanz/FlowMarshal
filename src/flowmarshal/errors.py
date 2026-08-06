"""Exception hierarchy.

Every error carries an actionable message: what failed, where, and what the
user can do about it. The CLI renders ``FlowMarshalError`` without a traceback;
anything else is a bug and is allowed to surface.
"""

from __future__ import annotations

from pathlib import Path

__all__ = [
    "AgentExecutionError",
    "AgentNotExecutableError",
    "AssignmentNotFoundError",
    "AssignmentNotTransferableError",
    "BranchProtectedError",
    "CheckpointError",
    "ConfigurationError",
    "CorruptEventLogError",
    "EventLogError",
    "EventSequenceError",
    "EventTaskMismatchError",
    "EventTooLargeError",
    "FlowMarshalError",
    "GitCommandError",
    "HandoffError",
    "InvalidBranchNameError",
    "InvalidIdentifierError",
    "InvalidTransitionError",
    "NotAGitRepositoryError",
    "ProjectNotInitializedError",
    "ProjectionError",
    "ReconciliationError",
    "TaskAlreadyExistsError",
    "TaskNotFoundError",
    "UnknownAgentError",
    "UnsupportedEventSchemaError",
    "UnsupportedSchemaError",
    "WorkspaceAlreadyExistsError",
    "WorkspaceCompensationError",
    "WorkspaceDirtyError",
    "WorkspaceError",
    "WorkspaceNotFoundError",
    "WorkspacePathError",
    "WorkspacePathTooLongError",
]


class FlowMarshalError(Exception):
    """Base class for every expected FlowMarshal failure."""

    exit_code: int = 2


class ConfigurationError(FlowMarshalError):
    """Raised when a configuration file is unreadable or invalid."""

    def __init__(self, message: str, *, path: Path | None = None) -> None:
        self.path = path
        full = f"{path}: {message}" if path is not None else message
        super().__init__(full)


class UnknownAgentError(FlowMarshalError):
    """Raised when an agent id does not exist in the registry."""

    def __init__(self, agent_id: str, known: tuple[str, ...]) -> None:
        self.agent_id = agent_id
        self.known = known
        super().__init__(
            f"Unknown agent {agent_id!r}. Known agents: {', '.join(known)}. "
            f"Run 'flowmarshal agent list' to see the configured executables."
        )


class ProjectNotInitializedError(FlowMarshalError):
    """Raised when an operation needs a ``.flowmarshal`` directory that is missing."""

    def __init__(self, root: Path) -> None:
        self.root = root
        super().__init__(
            f"No '.flowmarshal' directory found under {root}. Run 'flowmarshal init' first."
        )


class NotAGitRepositoryError(FlowMarshalError):
    """Raised when a command needs a repository and the path is not inside one."""

    def __init__(self, path: Path) -> None:
        self.path = path
        super().__init__(
            f"{path} is not inside a Git repository. FlowMarshal records the branch and "
            f"commit a task starts from, so run this from a repository (or 'git init' one)."
        )


# --------------------------------------------------------------------------- #
# Agents
# --------------------------------------------------------------------------- #


class AgentNotExecutableError(FlowMarshalError):
    """Raised when an agent exists but cannot be run yet.

    Phase 2 can only execute the built-in ``fake`` agent. The real CLIs are
    wired for diagnostics only until phase 5 (ADR-0007).
    """

    def __init__(self, agent_id: str) -> None:
        self.agent_id = agent_id
        super().__init__(
            f"Agent {agent_id!r} cannot be executed yet: FlowMarshal only drives the "
            f"built-in 'fake' agent in this phase. Real agent execution arrives in "
            f"phase 5. Use '--agent fake' to exercise the task lifecycle."
        )


class AgentExecutionError(FlowMarshalError):
    """Raised when an agent execution could not be started or completed."""

    def __init__(self, agent_id: str, message: str) -> None:
        self.agent_id = agent_id
        super().__init__(f"Agent {agent_id!r} failed: {message}")


# --------------------------------------------------------------------------- #
# Tasks and assignments
# --------------------------------------------------------------------------- #


class InvalidIdentifierError(FlowMarshalError):
    """Raised when an id would be used as a path component but is malformed.

    Identifiers become directory names, so this check is what stops a crafted
    id from escaping the storage root. It is a domain error rather than a bare
    ``ValueError`` because it is almost always a typo at the command line, and
    a typo deserves a message rather than a traceback.
    """

    def __init__(self, value: str, kind: str, expected: str) -> None:
        self.value = value
        self.kind = kind
        super().__init__(
            f"{value!r} is not a valid {kind} id. Expected the form {expected}. "
            f"Run 'flowmarshal task list' to see the known ids."
        )


class TaskNotFoundError(FlowMarshalError):
    """Raised when a task id has no directory under the storage root."""

    def __init__(self, task_id: str, storage_root: Path) -> None:
        self.task_id = task_id
        super().__init__(
            f"Task {task_id!r} does not exist under {storage_root}. "
            f"Run 'flowmarshal task list' to see the known tasks."
        )


class TaskAlreadyExistsError(FlowMarshalError):
    """Raised when a generated task id collides with an existing one."""

    def __init__(self, task_id: str, path: Path) -> None:
        self.task_id = task_id
        super().__init__(f"Task {task_id!r} already exists at {path}; refusing to overwrite it.")


class AssignmentNotFoundError(FlowMarshalError):
    """Raised when an assignment id does not belong to the given task."""

    def __init__(self, assignment_id: str, task_id: str, known: tuple[str, ...]) -> None:
        self.assignment_id = assignment_id
        self.task_id = task_id
        known_text = ", ".join(known) if known else "(none yet)"
        super().__init__(
            f"Assignment {assignment_id!r} does not belong to task {task_id}. "
            f"Assignments on this task: {known_text}. "
            f"Run 'flowmarshal status {task_id}' to see them."
        )


class AssignmentNotTransferableError(FlowMarshalError):
    """Raised when a handoff targets an assignment in a terminal status."""

    def __init__(self, assignment_id: str, status: str) -> None:
        self.assignment_id = assignment_id
        self.status = status
        super().__init__(
            f"Assignment {assignment_id} is {status} and cannot be handed off. "
            f"Only assignments that have not reached a terminal status can be transferred."
        )


class HandoffError(FlowMarshalError):
    """Raised when a handoff is rejected before anything is persisted."""


# --------------------------------------------------------------------------- #
# Event log
# --------------------------------------------------------------------------- #


class EventLogError(FlowMarshalError):
    """Base class for every failure reading or writing ``events.jsonl``."""


class CorruptEventLogError(EventLogError):
    """Raised when a line cannot be parsed or validated.

    Never repaired silently: the event log is the canonical history, so a
    damaged one is reported with its exact line number for inspection.
    """

    def __init__(self, path: Path, line_number: int, reason: str) -> None:
        self.path = path
        self.line_number = line_number
        super().__init__(
            f"{path}: line {line_number} is corrupt: {reason}. "
            f"The event log is the canonical history and is never repaired automatically; "
            f"inspect the file before continuing."
        )


class EventSequenceError(EventLogError):
    """Raised on a duplicated, missing or out-of-order sequence number."""

    def __init__(self, path: Path, line_number: int, expected: int, found: int) -> None:
        self.path = path
        self.line_number = line_number
        self.expected = expected
        self.found = found
        if found == expected - 1:
            problem = "duplicated sequence"
        elif found > expected:
            problem = f"gap in the sequence ({found - expected} event(s) missing)"
        else:
            problem = "events are out of order"
        super().__init__(
            f"{path}: line {line_number} has sequence {found} but {expected} was expected: "
            f"{problem}. The log is append-only and must be contiguous."
        )


class EventTaskMismatchError(EventLogError):
    """Raised when an event in a task's log belongs to a different task."""

    def __init__(self, path: Path, line_number: int, expected: str, found: str) -> None:
        self.path = path
        self.line_number = line_number
        super().__init__(
            f"{path}: line {line_number} belongs to task {found!r}, but this log is for "
            f"{expected!r}. Events from two tasks have been mixed into one file."
        )


class UnsupportedSchemaError(FlowMarshalError):
    """Raised when a persisted document declares a schema version we cannot read."""

    def __init__(self, path: Path, found: object, supported: int) -> None:
        self.path = path
        self.found = found
        super().__init__(
            f"{path}: schema_version {found!r} is not supported (this build reads version "
            f"{supported}). Upgrade FlowMarshal rather than editing the file."
        )


class UnsupportedEventSchemaError(EventLogError):
    """Raised when an event declares an unknown ``schema_version``."""

    def __init__(self, path: Path, line_number: int, found: object, supported: int) -> None:
        self.path = path
        self.line_number = line_number
        self.found = found
        super().__init__(
            f"{path}: line {line_number} declares schema_version {found!r}, but this build "
            f"reads version {supported}. Upgrade FlowMarshal rather than editing the log."
        )


class EventTooLargeError(EventLogError):
    """Raised when a single event would exceed the per-event size limit.

    Large blobs belong in checkpoint files, not in the append-only log: one
    oversized line makes the whole history slow to read and easy to truncate.
    """

    def __init__(self, task_id: str, size: int, limit: int) -> None:
        self.task_id = task_id
        self.size = size
        self.limit = limit
        super().__init__(
            f"Refusing to append a {size} byte event to task {task_id}: the limit is "
            f"{limit} bytes. Store large payloads as checkpoint files and reference them."
        )


# --------------------------------------------------------------------------- #
# Projection
# --------------------------------------------------------------------------- #


class ProjectionError(FlowMarshalError):
    """Base class for failures while projecting events into state."""


class InvalidTransitionError(ProjectionError):
    """Raised when an event cannot be applied to the state that precedes it."""

    def __init__(self, sequence: int, event_type: str, reason: str) -> None:
        self.sequence = sequence
        self.event_type = event_type
        super().__init__(
            f"Event {sequence} ({event_type}) cannot be applied: {reason}. "
            f"The event log describes a state transition that is not possible."
        )


# --------------------------------------------------------------------------- #
# Checkpoints
# --------------------------------------------------------------------------- #


class CheckpointError(FlowMarshalError):
    """Raised when a checkpoint could not be captured or written.

    When this is raised no event has been appended: a checkpoint that failed
    halfway must not leave a ``CHECKPOINT_CREATED`` behind.
    """


# --------------------------------------------------------------------------- #
# Git and workspaces
# --------------------------------------------------------------------------- #


class GitCommandError(FlowMarshalError):
    """Raised when a git command FlowMarshal depends on failed."""

    def __init__(self, command: str, detail: str, *, cwd: Path | None = None) -> None:
        self.command = command
        where = f" in {cwd}" if cwd is not None else ""
        super().__init__(f"'git {command}' failed{where}: {detail}")


class InvalidBranchNameError(FlowMarshalError):
    """Raised when a branch name would not be a safe, valid ref."""

    def __init__(self, branch: str, reason: str) -> None:
        self.branch = branch
        super().__init__(
            f"{branch!r} is not a usable branch name: {reason}. FlowMarshal derives branch "
            f"names from identifiers only, never from a task title."
        )


class WorkspaceError(FlowMarshalError):
    """Base class for workspace failures."""


class WorkspaceNotFoundError(WorkspaceError):
    """Raised when a workspace id does not belong to the given task."""

    def __init__(self, workspace_id: str, task_id: str, known: tuple[str, ...]) -> None:
        self.workspace_id = workspace_id
        known_text = ", ".join(known) if known else "(none yet)"
        super().__init__(
            f"Workspace {workspace_id!r} does not belong to task {task_id}. "
            f"Workspaces on this task: {known_text}. "
            f"Run 'flowmarshal workspace list {task_id}' to see them."
        )


class WorkspaceAlreadyExistsError(WorkspaceError):
    """Raised when an assignment already owns a live workspace."""

    def __init__(self, assignment_id: str, workspace_id: str) -> None:
        self.assignment_id = assignment_id
        self.workspace_id = workspace_id
        super().__init__(
            f"Assignment {assignment_id} already uses workspace {workspace_id}. "
            f"A line of work keeps one workspace; preparing another would split it."
        )


class WorkspaceDirtyError(WorkspaceError):
    """Raised when removal would discard uncommitted work."""

    def __init__(self, workspace_id: str, path: Path, changes: int) -> None:
        self.workspace_id = workspace_id
        super().__init__(
            f"Workspace {workspace_id} has {changes} uncommitted change(s) in {path}. "
            f"Removing it would discard them. Commit them, or pass --force to accept the loss."
        )


class WorkspacePathError(WorkspaceError):
    """Raised when a path fails the managed-root whitelist.

    Every destructive operation checks this first. FlowMarshal never runs a
    recursive delete on a path it was handed; it delegates to
    ``git worktree remove``, and this check is the layer in front of that.
    """

    def __init__(self, path: Path, reason: str) -> None:
        self.path = path
        super().__init__(
            f"Refusing to operate on {path}: {reason}. FlowMarshal only touches worktrees "
            f"inside its managed workspace root."
        )


class WorkspacePathTooLongError(WorkspaceError):
    """Raised when a planned worktree path leaves too little room for project files."""

    def __init__(self, path: Path, length: int, threshold: int) -> None:
        self.path = path
        super().__init__(
            f"The worktree path would be {length} characters, over the {threshold} character "
            f"threshold:\n  {path}\n"
            f"Windows limits most paths to 260 characters, and the project's own files are "
            f"nested below this one. Configure a shorter 'workspace.root', or raise "
            f"'workspace.path_warning_threshold' if long paths are enabled on this machine."
        )


class WorkspaceCompensationError(WorkspaceError):
    """Raised when a worktree was created but could not be recorded or undone.

    This is the honest report of a partial failure: Git changed, FlowMarshal's
    history did not, and the automatic rollback also failed. Nothing is hidden,
    and the message carries what is needed to finish by hand.
    """

    def __init__(
        self,
        *,
        repository_root: Path,
        worktree_path: Path,
        branch: str,
        cause: str,
        compensation_detail: str,
    ) -> None:
        self.repository_root = repository_root
        self.worktree_path = worktree_path
        self.branch = branch
        super().__init__(
            f"A worktree was created but could not be recorded, and the automatic rollback "
            f"failed.\n"
            f"  cause          {cause}\n"
            f"  rollback       {compensation_detail}\n"
            f"  repository     {repository_root}\n"
            f"  worktree path  {worktree_path}\n"
            f"  branch         {branch}\n"
            f"Finish by hand from the repository:\n"
            f'  git worktree remove --force "{worktree_path}"\n'
            f"  git branch --delete {branch}\n"
            f"Then run 'flowmarshal workspace reconcile <task-id> --check'."
        )


class BranchProtectedError(WorkspaceError):
    """Raised when a branch is refused for deletion."""

    def __init__(self, branch: str, reason: str) -> None:
        self.branch = branch
        super().__init__(f"Refusing to delete branch {branch!r}: {reason}.")


class ReconciliationError(WorkspaceError):
    """Raised when a divergence cannot be repaired without a human decision."""
