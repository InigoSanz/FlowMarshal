"""How FlowMarshal names the branches it creates.

Centralised on purpose. A branch name derived ad hoc at each call site would
eventually include a task title, and a title can contain spaces, accents,
slashes, a colon, or the name of a customer. None of those belong in a ref name,
and some of them belong in no shared history at all.

Names are therefore derived **only from identifiers**, which are already
constrained to ``[0-9A-Z-]``. That makes them deterministic, safe and free of
anything the user typed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from flowmarshal.errors import InvalidBranchNameError

__all__ = ["BranchNamePolicy"]

#: Every branch FlowMarshal creates lives under this namespace, which is what
#: makes "is this branch ours?" answerable without a registry lookup.
BRANCH_NAMESPACE = "flowmarshal"

INTEGRATION_SEGMENT = "integration"

#: Well below the ~255 byte limit of most filesystems used for loose refs, and
#: short enough to fit in a terminal next to a path.
MAX_BRANCH_LENGTH = 120

#: Conservative: a subset of what git accepts, chosen so the result is also a
#: valid path component on Windows.
_SAFE_SEGMENT = re.compile(r"^[a-z0-9][a-z0-9._-]*$")

#: Names Windows refuses as path components, which loose refs become.
_RESERVED_SEGMENTS = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{index}" for index in range(1, 10)),
        *(f"lpt{index}" for index in range(1, 10)),
    }
)


@dataclass(frozen=True, slots=True)
class BranchNamePolicy:
    """Builds and validates the branch names FlowMarshal owns.

    Format::

        flowmarshal/<task-short>/<workspace-short>
        flowmarshal/<task-short>/integration

    For example::

        flowmarshal/fm-20260806-ab12cd34/ws-ef56gh78
    """

    namespace: str = BRANCH_NAMESPACE
    max_length: int = MAX_BRANCH_LENGTH

    def for_workspace(self, task_id: str, workspace_id: str) -> str:
        """Branch for an assignment workspace.

        Raises:
            InvalidBranchNameError: The identifiers do not produce a safe name.
        """
        name = f"{self.namespace}/{task_id.lower()}/{workspace_id.lower()}"
        self.validate(name)
        return name

    def for_integration(self, task_id: str) -> str:
        """Branch for the integration workspace of a task."""
        name = f"{self.namespace}/{task_id.lower()}/{INTEGRATION_SEGMENT}"
        self.validate(name)
        return name

    def owns(self, branch: str) -> bool:
        """True when ``branch`` is inside the FlowMarshal namespace.

        Used before deleting anything: a branch outside the namespace was not
        created here and is never a candidate for removal.
        """
        return branch.startswith(f"{self.namespace}/")

    def validate(self, branch: str) -> None:
        """Check a name against this policy.

        This is a local, conservative check. It does **not** replace
        ``git check-ref-format``, which the Git client runs as well: git is the
        authority on what it will accept, and a second opinion that disagreed
        silently would be worse than none.

        Raises:
            InvalidBranchNameError: The name violates the policy.
        """
        if not branch:
            raise InvalidBranchNameError(branch, "it is empty")
        if len(branch) > self.max_length:
            raise InvalidBranchNameError(
                branch, f"it is {len(branch)} characters, over the {self.max_length} limit"
            )
        if branch != branch.strip():
            raise InvalidBranchNameError(branch, "it has leading or trailing whitespace")

        segments = branch.split("/")
        if len(segments) < 2:
            raise InvalidBranchNameError(branch, "it has no namespace segment")

        for segment in segments:
            if not _SAFE_SEGMENT.match(segment):
                raise InvalidBranchNameError(
                    branch,
                    f"segment {segment!r} must match [a-z0-9][a-z0-9._-]*",
                )
            if segment.lower() in _RESERVED_SEGMENTS:
                raise InvalidBranchNameError(
                    branch, f"segment {segment!r} is a reserved Windows device name"
                )
            if segment.endswith(".lock"):
                raise InvalidBranchNameError(branch, f"segment {segment!r} ends with '.lock'")
