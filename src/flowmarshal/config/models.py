"""Validated configuration model.

The same model describes the global file and the project file; the project
values simply win. Validation happens once, after merging, so a project file
cannot smuggle in an invalid combination.
"""

from __future__ import annotations

from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from flowmarshal.config.paths import default_storage_root, expand_path
from flowmarshal.domain.agents import AgentCapabilities, AgentId

__all__ = [
    "DEFAULT_AGENT_EXECUTABLES",
    "MAX_PARALLEL_AGENTS",
    "AgentSettings",
    "DefaultsSettings",
    "ExecutionSettings",
    "FlowMarshalConfig",
    "ProcessSettings",
    "ProjectSettings",
    "PtySettings",
    "StorageSettings",
    "WorkspaceSettings",
    "default_agent_settings",
]

#: Executable each agent ships under. ``fake`` is internal and never resolved
#: on PATH: it exists so the pipeline can be exercised without agent quota.
DEFAULT_AGENT_EXECUTABLES: dict[AgentId, str] = {
    AgentId.CLAUDE: "claude",
    AgentId.CODEX: "codex",
    AgentId.CURSOR: "agent",
    AgentId.ANTIGRAVITY: "agy",
    AgentId.FAKE: "internal",
}


class AgentSettings(BaseModel):
    """Per-agent configuration. No model name or flag is hardcoded in code."""

    model_config = ConfigDict(extra="forbid")

    executable: str = Field(min_length=1)
    enabled: bool = True
    model: str | None = None
    version_args: list[str] = Field(default_factory=lambda: ["--version"])
    """Arguments used by ``agent probe``. Empty disables the version query."""

    probe_timeout_seconds: float = Field(default=15.0, gt=0)
    planning_timeout_seconds: float = Field(default=600.0, gt=0, le=86_400.0)
    planning_retry_attempts: int = Field(default=1, ge=0, le=3)
    """Automatic corrections allowed when this agent returns an invalid plan.

    One by default, and never applied to a quota, auth or timeout failure:
    retrying those spends the user's quota on a request that already failed.
    """

    capabilities: AgentCapabilities | None = None
    """Overrides the adapter's declared capabilities. ``None`` keeps them.

    From phase 5 these are only a *declaration*: what FlowMarshal acts on comes
    from probing the installed CLI (ADR-0013).
    """


class ProjectSettings(BaseModel):
    """Identity of the repository FlowMarshal is operating on."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    base_branch: str = "main"


class DefaultsSettings(BaseModel):
    """Orchestration defaults consumed from phase 4 onwards."""

    model_config = ConfigDict(extra="forbid")

    coordinator: str = AgentId.CLAUDE.value
    integration_agent: str = AgentId.CODEX.value
    require_approval_before_push: bool = True
    auto_handoff_on_quota: bool = False


class StorageSettings(BaseModel):
    """Where worktrees, tasks and logs are kept."""

    model_config = ConfigDict(extra="forbid")

    root: Path = Field(default_factory=default_storage_root)

    @field_validator("root", mode="before")
    @classmethod
    def _expand(cls, value: object) -> object:
        if isinstance(value, str | Path):
            return expand_path(value)
        return value


class PtySettings(BaseModel):
    """Configuration for the future .NET ConPTY host (see docs/pty-host.md)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    host_path: Path | None = None
    """Path to ``FlowMarshal.PtyHost.exe``. ``None`` means "not configured yet"."""

    @field_validator("host_path", mode="before")
    @classmethod
    def _expand(cls, value: object) -> object:
        if isinstance(value, str | Path):
            return expand_path(value)
        return value


class WorkspaceSettings(BaseModel):
    """Where isolated worktrees are created, and how long their paths may be."""

    model_config = ConfigDict(extra="forbid")

    root: Path | None = None
    """Worktree root. ``None`` uses ``<storage.root>\\w``.

    Configurable because the default sits under ``%LOCALAPPDATA%``, and on a
    machine with deeply nested projects a shorter root (``D:\\w``) can be the
    difference between a usable worktree and one that breaks at MAX_PATH.
    """

    path_warning_threshold: int = Field(default=200, gt=0)
    """Longest worktree path FlowMarshal will create.

    Windows caps most paths at 260 characters and the project's own files nest
    below this one, so the default leaves 60 characters of headroom. Raise it
    only if long paths are enabled on the machine.
    """

    @field_validator("root", mode="before")
    @classmethod
    def _expand(cls, value: object) -> object:
        if isinstance(value, str | Path):
            return expand_path(value)
        return value


class ProcessSettings(BaseModel):
    """Defaults applied to externally launched commands."""

    model_config = ConfigDict(extra="forbid")

    default_timeout_seconds: float = Field(default=60.0, gt=0)
    kill_grace_seconds: float = Field(default=3.0, gt=0)


#: Upper bound on concurrent agents. Not a performance guess: each one owns a
#: worktree and a provider session, and a machine running sixteen coding agents
#: at once has stopped being supervisable by the person sitting at it.
MAX_PARALLEL_AGENTS = 8


class ExecutionSettings(BaseModel):
    """How managed agent runs behave (phase 5)."""

    model_config = ConfigDict(extra="forbid")

    max_parallel: int = Field(default=2, ge=1, le=MAX_PARALLEL_AGENTS)
    """Agents FlowMarshal may run at the same time."""

    default_timeout_seconds: float = Field(default=3600.0, gt=0, le=86_400.0)

    log_max_bytes: int = Field(default=10 * 1024 * 1024, ge=64 * 1024)
    """Cap per stream, per execution. Beyond it the log is truncated with a marker."""

    redaction_patterns: list[str] = Field(default_factory=list)
    """Extra regular expressions redacted from logs, on top of the built-ins."""

    secret_flags: list[str] = Field(default_factory=list)
    """Extra argument names whose value is redacted, on top of the built-ins."""


def default_agent_settings() -> dict[str, AgentSettings]:
    """The built-in agent map.

    Also used by the loader as the lowest configuration layer, so a project can
    override one agent without having to restate the other four.
    """
    return {
        AgentId.CLAUDE.value: AgentSettings(executable="claude"),
        AgentId.CODEX.value: AgentSettings(executable="codex"),
        AgentId.CURSOR.value: AgentSettings(executable="agent"),
        AgentId.ANTIGRAVITY.value: AgentSettings(executable="agy"),
        AgentId.FAKE.value: AgentSettings(executable="internal", version_args=[]),
    }


class FlowMarshalConfig(BaseModel):
    """The effective configuration after merging global and project files."""

    model_config = ConfigDict(extra="forbid")

    version: int = 1
    project: ProjectSettings = Field(default_factory=ProjectSettings)
    agents: dict[str, AgentSettings] = Field(default_factory=default_agent_settings)
    defaults: DefaultsSettings = Field(default_factory=DefaultsSettings)
    storage: StorageSettings = Field(default_factory=StorageSettings)
    workspace: WorkspaceSettings = Field(default_factory=WorkspaceSettings)
    pty: PtySettings = Field(default_factory=PtySettings)
    processes: ProcessSettings = Field(default_factory=ProcessSettings)
    execution: ExecutionSettings = Field(default_factory=ExecutionSettings)

    @field_validator("agents")
    @classmethod
    def _reject_unknown_agents(cls, value: dict[str, AgentSettings]) -> dict[str, AgentSettings]:
        known = {member.value for member in AgentId}
        unknown = sorted(set(value) - known)
        if unknown:
            msg = (
                f"unknown agent id(s) {', '.join(unknown)}; "
                f"supported ids are {', '.join(sorted(known))}"
            )
            raise ValueError(msg)
        return value

    @model_validator(mode="after")
    def _defaults_reference_known_agents(self) -> Self:
        for field_name in ("coordinator", "integration_agent"):
            agent_id = getattr(self.defaults, field_name)
            if agent_id not in self.agents:
                msg = (
                    f"defaults.{field_name} points at {agent_id!r}, which is not "
                    f"configured under 'agents' ({', '.join(sorted(self.agents))})"
                )
                raise ValueError(msg)
        return self

    def agent(self, agent_id: str) -> AgentSettings | None:
        """Settings for ``agent_id``, or ``None`` when it is not configured."""
        return self.agents.get(agent_id)
