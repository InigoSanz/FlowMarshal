"""Application services: the use cases the CLI invokes.

Each service orchestrates domain objects and repositories. Typer commands
validate input and render output; everything between the two lives here.
"""

from __future__ import annotations

from flowmarshal.application.approve_plan import (
    ApprovalPreview,
    ApprovedPlan,
    ApprovePlanService,
    RejectPlanService,
)
from flowmarshal.application.complete_assignment import (
    CompleteAssignmentService,
    CompletedAssignment,
)
from flowmarshal.application.create_assignment import CreateAssignmentService
from flowmarshal.application.create_checkpoint import CreateCheckpointService
from flowmarshal.application.create_task import CreateTaskService, NewTaskRequest
from flowmarshal.application.dependencies import TaskServices
from flowmarshal.application.handoff import HandoffService
from flowmarshal.application.plan_authoring import (
    GeneratePlanService,
    ImportPlanService,
    RegeneratePlanService,
    RevisePlanService,
    load_plan_document,
)
from flowmarshal.application.plan_queries import (
    AssignmentView,
    ListAssignmentsService,
    ListPlansService,
    PlanSummary,
    PlanView,
    ShowPlanService,
    ValidatePlanService,
)
from flowmarshal.application.plan_revisions import PlanRevisionWriter, RecordedRevision
from flowmarshal.application.planning_context import PlanningContextCollector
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
    "ApprovalPreview",
    "ApprovePlanService",
    "ApprovedPlan",
    "AssignmentView",
    "CompleteAssignmentService",
    "CompletedAssignment",
    "CreateAssignmentService",
    "CreateCheckpointService",
    "CreateTaskService",
    "Divergence",
    "DivergenceKind",
    "GeneratePlanService",
    "HandoffService",
    "ImportPlanService",
    "ListAssignmentsService",
    "ListPlansService",
    "ListTasksService",
    "ListWorkspacesService",
    "NewTaskRequest",
    "PlanRevisionWriter",
    "PlanSummary",
    "PlanView",
    "PlanningContextCollector",
    "PrepareWorkspaceService",
    "PreparedWorkspace",
    "ReadEventsService",
    "RebuildOutcome",
    "RebuildTaskStateService",
    "ReconcileReport",
    "ReconcileWorkspacesService",
    "RecordedRevision",
    "RegeneratePlanService",
    "RejectPlanService",
    "RemoveWorkspaceService",
    "RemovedWorkspace",
    "RevisePlanService",
    "ShowPlanService",
    "ShowTaskService",
    "ShowWorkspaceService",
    "StartAssignmentService",
    "StartedAssignment",
    "TaskServices",
    "TaskSummary",
    "TaskView",
    "ValidatePlanService",
    "WorkspaceDetail",
    "WorkspaceView",
    "load_plan_document",
]
