"""Rebuilding agent executions from persisted state.

Every FlowMarshal command is a separate, short-lived process. By the time
``checkpoint create`` runs, the ``AgentExecution`` returned by ``task start``
belongs to a process that exited long ago.

Rather than pretend otherwise with a daemon or a cache, executions are treated
as plain values and reconstructed from the assignment. Adapters are written to
accept a reconstructed execution, which is also what makes them testable
without a live run.
"""

from __future__ import annotations

from pathlib import Path

from flowmarshal.domain.assignments import Assignment
from flowmarshal.domain.execution import AgentExecution, AgentExecutionStatus
from flowmarshal.errors import HandoffError

__all__ = ["execution_from_assignment"]


def execution_from_assignment(assignment: Assignment, workspace: Path) -> AgentExecution:
    """Rebuild the execution described by ``assignment``.

    Raises:
        HandoffError: The assignment was never started, so there is no
            execution to describe.
    """
    if assignment.execution_id is None:
        raise HandoffError(
            f"Assignment {assignment.assignment_id} has never been started, so it has no "
            f"execution to checkpoint. Run 'flowmarshal task start' for it first."
        )

    return AgentExecution(
        execution_id=assignment.execution_id,
        agent_id=assignment.agent_id,
        assignment_id=assignment.assignment_id,
        task_id=assignment.task_id,
        status=AgentExecutionStatus.RUNNING,
        started_at=assignment.created_at,
        workspace=workspace,
    )
