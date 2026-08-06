"""Rendering the briefing handed to an agent.

Persisted under ``prompts/`` so that a handoff months later can show exactly
what each agent was told, rather than a reconstruction of it.
"""

from __future__ import annotations

from flowmarshal.domain.checkpoints import CheckpointManifest
from flowmarshal.domain.tasks import TaskSpec

__all__ = ["build_briefing"]

#: Verbatim from the product guide. The point of a handoff is that the next
#: agent verifies the state itself instead of trusting a summary.
_HANDOFF_INSTRUCTIONS = """\
Continue this assignment from its current state.

Do not assume the previous agent's conclusions are correct.
Inspect the code, the diff and the test results.
Keep the changes that are valid.
Fix anything left incomplete.
Do not modify things outside this assignment without justifying it.
"""


def build_briefing(
    spec: TaskSpec,
    *,
    assignment_id: str,
    agent_id: str,
    predecessor: CheckpointManifest | None = None,
) -> str:
    """Render the Markdown briefing for one assignment.

    Args:
        spec: The task contract, reproduced verbatim.
        assignment_id: Assignment the agent is being given.
        agent_id: Agent receiving the briefing.
        predecessor: Checkpoint being handed over, when this is a relay.
    """
    lines: list[str] = [
        f"# Task {spec.id}",
        "",
        f"**{spec.title}**",
        "",
    ]

    if spec.description:
        lines.extend([spec.description, ""])

    lines.extend(
        [
            "## Assignment",
            "",
            f"- Assignment: `{assignment_id}`",
            f"- Agent: `{agent_id}`",
            f"- Repository: `{spec.repository.root}`",
            f"- Base branch: `{spec.repository.base_branch or '(detached HEAD)'}`",
            f"- Base commit: `{spec.repository.base_commit or '(no commits yet)'}`",
            "",
        ]
    )

    if spec.acceptance_criteria:
        lines.append("## Acceptance criteria")
        lines.append("")
        lines.extend(f"- {item}" for item in spec.acceptance_criteria)
        lines.append("")

    if spec.constraints:
        lines.append("## Constraints")
        lines.append("")
        lines.extend(f"- {item}" for item in spec.constraints)
        lines.append("")

    if predecessor is not None:
        lines.extend(_render_handover(predecessor))

    return "\n".join(lines).rstrip() + "\n"


def _render_handover(checkpoint: CheckpointManifest) -> list[str]:
    contribution = checkpoint.contribution
    git = checkpoint.git

    lines = [
        "## Handover",
        "",
        f"- Checkpoint: `{checkpoint.checkpoint_id}`",
        f"- Previous assignment: `{checkpoint.assignment_id}` (agent `{checkpoint.agent_id}`)",
        f"- Branch: `{git.branch or '(detached HEAD)'}`",
        f"- HEAD: `{git.head_commit or '(no commits yet)'}`",
        f"- Working tree: {'dirty' if git.is_dirty else 'clean'}",
        "",
    ]

    if git.staged_files:
        lines.append("### Staged files")
        lines.append("")
        lines.extend(f"- `{path}`" for path in git.staged_files)
        lines.append("")

    if git.modified_files:
        lines.append("### Modified files")
        lines.append("")
        lines.extend(f"- `{path}`" for path in git.modified_files)
        lines.append("")

    if git.untracked_files:
        lines.append("### Untracked files")
        lines.append("")
        lines.extend(f"- `{path}`" for path in git.untracked_files)
        lines.append("")
        lines.append(
            "> Their contents are not stored in the checkpoint. Continue in the "
            "same workspace, or recreate them."
        )
        lines.append("")

    if contribution.summary:
        lines.extend(["### Previous agent's summary", "", contribution.summary, ""])

    for heading, items in (
        ("Reported as done", contribution.completed),
        ("Reported as pending", contribution.pending),
        ("Failed attempts", contribution.failed_attempts),
    ):
        if items:
            lines.append(f"### {heading}")
            lines.append("")
            lines.extend(f"- {item}" for item in items)
            lines.append("")

    if contribution.notes:
        lines.extend(["### Notes", "", contribution.notes, ""])

    lines.extend(["## How to proceed", "", _HANDOFF_INSTRUCTIONS])
    return lines
