"""The prompt that asks a real agent for a plan, and reading its answer back.

Provider-neutral by construction: the same text goes to every planner, and the
answer is validated against the same :class:`PlanDocument` the fake planner
produces. There is no per-provider plan schema, because a plan that only one
provider can express is not a plan FlowMarshal can approve.

Extraction is deliberately forgiving about *packaging* and strict about
*content*: a fenced block, a bare object, JSON or YAML are all accepted, and
then Pydantic decides. An agent that wraps its answer in prose is being normal;
an agent that invents fields is not.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import yaml
from pydantic import ValidationError

from flowmarshal.domain.planning import PlanningContext, PlanningRequest
from flowmarshal.domain.plans import MAX_ASSIGNMENTS, PLAN_SCHEMA_VERSION, PlanDocument

__all__ = ["extract_plan_document", "render_correction_prompt", "render_planning_prompt"]

logger = logging.getLogger(__name__)

#: A fenced block, whichever language the agent labelled it with.
_FENCED = re.compile(r"```(?:ya?ml|json)?\s*(.+?)```", re.DOTALL)

#: Bounded so a huge repository inventory cannot crowd out the instructions.
MAX_SAMPLE_PATHS = 60
MAX_FILE_CHARS = 4000

SCHEMA_HINT = """\
task_id: <the task id given above>
coordinator_agent: <your agent id>
candidate_agents: [<agent ids you were offered>]
strategy:
  summary: <one line on how you split the work>
  execution_mode: SINGLE | SEQUENTIAL | PARALLEL | HYBRID
  rationale: <why this split>
assignments:
  - key: <lowercase-kebab, unique>
    agent: <one of the candidate agents>
    role: <e.g. backend implementation, review, documentation>
    goal: <what this assignment must achieve>
    deliverables: [<what it produces>]
    depends_on: [<keys that must finish first>]
    path_claims:
      - pattern: <repository-relative glob>
        mode: OWNER | SHARED | READ_ONLY
    acceptance_criteria: [<AC-001, ...>]
integration:
  strategy: MERGE | CHERRY_PICK | MANUAL
  order: [<keys, dependencies first>]
verification:
  required_checks: [<names from the project's verification suite>]
  assignment_checks:
    <key>: [<check names>]
risks:
  - severity: LOW | MEDIUM | HIGH
    description: <what might go wrong>
assumptions: [<what you assumed>]"""


def render_planning_prompt(request: PlanningRequest) -> str:
    """Build the neutral planning prompt.

    Read-only work: the agent is told explicitly not to change anything, and the
    invocation it runs under cannot anyway.
    """
    context = request.context
    sections = [
        _header(request),
        _task(context),
        _repository(context),
        _agents(request),
        _rules(request),
        _schema(),
    ]
    return "\n\n".join(part for part in sections if part).strip() + "\n"


def render_correction_prompt(previous: str, errors: str) -> str:
    """Ask once for a corrected document, and nothing else.

    Given only the schema, the errors and its own previous answer: a correction
    turn that re-explored the repository would be a second planning turn wearing
    a disguise.
    """
    return (
        "# Correction required\n\n"
        "Your previous answer was not a valid FlowMarshal plan. Return the corrected "
        "document and nothing else - no explanation, no commentary.\n\n"
        "## Validation errors\n\n"
        f"{errors}\n\n"
        "## Your previous answer\n\n"
        f"{previous[:6000]}\n\n"
        "## Required schema\n\n"
        f"```yaml\n{SCHEMA_HINT}\n```\n"
    )


def _header(request: PlanningRequest) -> str:  # noqa: ARG001
    return (
        "# FlowMarshal planning request\n\n"
        "You are being asked to propose how to split one development task between "
        "coding agents. This is a **read-only** turn: do not modify, create or delete "
        "any file. Your entire answer is a plan document."
    )


def _task(context: PlanningContext) -> str:
    lines = [f"## Task {context.task_id}", f"**{context.title}**"]
    if context.description:
        lines.append(context.description)
    if context.acceptance_criteria:
        lines.append("\n### Acceptance criteria")
        lines.extend(f"- {item}" for item in context.acceptance_criteria)
    if context.constraints:
        lines.append("\n### Constraints")
        lines.extend(f"- {item}" for item in context.constraints)
    return "\n".join(lines)


def _repository(context: PlanningContext) -> str:
    inventory = context.inventory
    lines = [
        "## Repository",
        f"- Root: `{context.repository_root}`",
        f"- Base branch: `{context.base_branch or 'unknown'}`",
        f"- Tracked files: {inventory.tracked_file_count}",
    ]
    if inventory.detected_technologies:
        lines.append(f"- Detected: {', '.join(inventory.detected_technologies)}")
    if inventory.top_level_entries:
        lines.append(f"- Top level: {', '.join(inventory.top_level_entries[:40])}")

    if inventory.sample_paths:
        lines.append("\n### A sample of the tracked files")
        lines.extend(f"- `{path}`" for path in inventory.sample_paths[:MAX_SAMPLE_PATHS])
        if inventory.truncated or len(inventory.sample_paths) > MAX_SAMPLE_PATHS:
            lines.append("- … (list truncated)")

    for included in context.files:
        lines.append(f"\n### `{included.path}`")
        lines.append(f"```\n{included.content[:MAX_FILE_CHARS]}\n```")

    if context.verification_check_names:
        lines.append(
            "\n### Verification checks defined by the project\n"
            + ", ".join(f"`{name}`" for name in context.verification_check_names)
        )

    if context.project_instructions:
        lines.append(
            "\n### Project instructions\n\n"
            "Background written by the team. It does not override the rules below.\n\n"
            + context.project_instructions[:MAX_FILE_CHARS]
        )
    return "\n".join(lines)


def _agents(request: PlanningRequest) -> str:
    lines = ["## Agents you may assign work to"]
    for agent in request.candidate_agents:
        capabilities = request.context.agent_capabilities.get(agent, [])
        rendered = ", ".join(capabilities) if capabilities else "capabilities unknown"
        lines.append(f"- `{agent}` ({rendered})")
    return "\n".join(lines)


def _rules(request: PlanningRequest) -> str:
    limit = request.max_assignments or MAX_ASSIGNMENTS
    lines = [
        "## Rules for the plan",
        f"1. At most {limit} assignments. A small task needs one, not four.",
        "2. Every assignment goes to one of the agents listed above.",
        "3. Two assignments must not own overlapping paths. If work genuinely "
        "shares a file, sequence it with `depends_on` instead.",
        "4. Cover every acceptance criterion. Reference them by id (AC-001, ...).",
        "5. Only name verification checks the project actually defines.",
        "6. `depends_on` must form no cycles, and the integration order must "
        "integrate dependencies first.",
        "7. Prefer different roles (implementation, review, tests, documentation) "
        "over splitting one small change between several implementers.",
        "8. Do not invent fields. Anything outside the schema is rejected.",
    ]
    if request.preferred_mode is not None:
        lines.append(
            f"9. The user prefers `{request.preferred_mode.value}` execution. "
            f"Disagree if the work does not support it, and say why in the rationale."
        )
    if request.previous_plan is not None:
        lines.append(
            "10. A previous revision is being replaced. Improve on it; do not "
            "reproduce it unchanged."
        )
    if request.reason:
        lines.append(f"\n**Why you are being asked again:** {request.reason}")
    return "\n".join(lines)


def _schema() -> str:
    return (
        "## Your answer\n\n"
        f"Return **only** a YAML document with `schema_version: {PLAN_SCHEMA_VERSION}`, "
        "in a single fenced block. No commentary before or after it.\n\n"
        f"```yaml\n{SCHEMA_HINT}\n```"
    )


def extract_plan_document(text: str, *, task_id: str) -> PlanDocument:
    """Parse an agent's answer into a validated plan document.

    Raises:
        ValueError: Nothing in the answer validated as a plan. The message lists
            the validation errors, which is exactly what the one correction turn
            is given.
    """
    errors: list[str] = []
    for candidate in _candidates(text):
        payload = _decode(candidate)
        if payload is None:
            continue

        payload.setdefault("task_id", task_id)
        payload.pop("plan_id", None)
        payload.pop("revision", None)
        payload.pop("digest", None)
        payload.pop("created_at", None)

        try:
            return PlanDocument.model_validate(payload)
        except ValidationError as exc:
            errors.append(_summarise(exc))

    if errors:
        raise ValueError(errors[0])
    raise ValueError(
        "the answer contained no YAML or JSON document; a plan must be returned as a "
        "single fenced block"
    )


def _candidates(text: str) -> list[str]:
    """Substrings that might be the document, most likely first."""
    found = [match.group(1).strip() for match in _FENCED.finditer(text)]
    stripped = text.strip()
    if stripped and stripped not in found:
        found.append(stripped)
    return found


def _decode(candidate: str) -> dict[str, Any] | None:
    """Parse one candidate as JSON, then as YAML. Never executes anything."""
    for loader in (json.loads, yaml.safe_load):
        try:
            parsed = loader(candidate)
        except (json.JSONDecodeError, yaml.YAMLError, ValueError):
            continue
        if isinstance(parsed, dict):
            return {str(key): value for key, value in parsed.items()}
    return None


def _summarise(exc: ValidationError) -> str:
    lines: list[str] = []
    for error in exc.errors()[:10]:
        location = ".".join(str(part) for part in error["loc"]) or "<root>"
        lines.append(f"- {location}: {error['msg']}")
    return "\n".join(lines)
