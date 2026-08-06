"""Application services: the use cases the CLI invokes.

Each service orchestrates domain objects and repositories. Typer commands
validate input and render output; everything between the two lives here.
"""

from __future__ import annotations

from flowmarshal.application.create_assignment import CreateAssignmentService
from flowmarshal.application.create_checkpoint import CreateCheckpointService
from flowmarshal.application.create_task import CreateTaskService, NewTaskRequest
from flowmarshal.application.dependencies import TaskServices
from flowmarshal.application.handoff import HandoffService
from flowmarshal.application.prepare_workspace import PreparedWorkspace, PrepareWorkspaceService
from flowmarshal.application.queries import (
    ListTasksService,
    ReadEventsService,
    ShowTaskService,
    TaskSummary,
    TaskView,
)
from flowmarshal.application.rebuild_state import RebuildOutcome, RebuildTaskStateService
from flowmarshal.application.reconcile_workspaces import (
    Divergence,
    DivergenceKind,
    ReconcileReport,
    ReconcileWorkspacesService,
)
from flowmarshal.application.remove_workspace import RemovedWorkspace, RemoveWorkspaceService
from flowmarshal.application.start_assignment import StartAssignmentService, StartedAssignment
from flowmarshal.application.workspace_queries import (
    ListWorkspacesService,
    ShowWorkspaceService,
    WorkspaceDetail,
    WorkspaceView,
)

__all__ = [
    "CreateAssignmentService",
    "CreateCheckpointService",
    "CreateTaskService",
    "Divergence",
    "DivergenceKind",
    "HandoffService",
    "ListTasksService",
    "ListWorkspacesService",
    "NewTaskRequest",
    "PrepareWorkspaceService",
    "PreparedWorkspace",
    "ReadEventsService",
    "RebuildOutcome",
    "RebuildTaskStateService",
    "ReconcileReport",
    "ReconcileWorkspacesService",
    "RemoveWorkspaceService",
    "RemovedWorkspace",
    "ShowTaskService",
    "ShowWorkspaceService",
    "StartAssignmentService",
    "StartedAssignment",
    "TaskServices",
    "TaskSummary",
    "TaskView",
    "WorkspaceDetail",
    "WorkspaceView",
]
