"""Configuration schema (`agentstack.yaml`, §5.2) and layered loading.

Precedence, highest first: CLI flags > project `agentstack.yaml` > `~/.agentstack/config.yaml`
> built-in defaults. Every key is optional; unknown keys are rejected so typos surface early.
"""

from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from agentstack.contracts import AgentName

PROJECT_CONFIG_NAME = "agentstack.yaml"
GLOBAL_DIR = Path.home() / ".agentstack"
GLOBAL_CONFIG_PATH = GLOBAL_DIR / "config.yaml"

ReasoningEffort = Literal["xhigh", "high", "low", "off"]


class GpuMode(StrEnum):
    """Accelerator selection for the local model backend."""

    AUTO = "auto"
    MLX = "mlx"
    CUDA = "cuda"
    NONE = "none"


class EngineName(StrEnum):
    """Local inference engine selection."""

    AUTO = "auto"
    OLLAMA = "ollama"
    LLAMACPP = "llamacpp"
    VLLM = "vllm"
    MLX_VLM = "mlx_vlm"


class GoogleAgent(StrEnum):
    """Which Google CLI backs the `google` agent."""

    AGY = "agy"
    GEMINI = "gemini"


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProviderLimits(_Section):
    """A numeric limit per cloud provider."""

    claude: float = Field(ge=0)
    codex: float = Field(ge=0)
    google: float = Field(ge=0)


class Budgets(_Section):
    """Spend and rate guards (USD per day, calls per hour, USD per task)."""

    usd_per_day: ProviderLimits = ProviderLimits(claude=15, codex=10, google=5)
    calls_per_hour: ProviderLimits = ProviderLimits(claude=40, codex=60, google=60)
    per_task_usd_max: float = Field(default=3.0, gt=0)


class Privacy(_Section):
    """Paths and content that must never reach a cloud agent."""

    local_only: list[str] = Field(default_factory=lambda: ["**/*.env", "**/.env", "secrets/**"])
    secret_scan: bool = True


class CategoryFloor(_Section):
    """Learned per-task-type starting-tier bias (active from M3)."""

    window: int = Field(default=20, ge=1)
    fail_rate: float = Field(default=0.4, gt=0, le=1)


class MetaRouter(_Section):
    """L3 adaptive router settings (M6)."""

    enabled: bool = True
    min_samples: int = Field(default=10, ge=1)
    success_threshold: float = Field(default=0.8, gt=0, le=1)
    explore_rate: float = Field(default=0.05, ge=0, le=1)
    shadow: bool = True


def _default_ladder() -> list[AgentName]:
    return ["local", "codex", "claude"]


def _default_lateral() -> dict[AgentName, AgentName]:
    return {"codex": "google", "google": "codex", "claude": "codex"}


class Routing(_Section):
    """Escalation ladder, lateral fallbacks and routing thresholds."""

    ladder: list[AgentName] = Field(default_factory=_default_ladder)
    lateral: dict[AgentName, AgentName] = Field(default_factory=_default_lateral)
    max_escalations: int = Field(default=2, ge=0, le=3)
    long_context_tokens: int = Field(default=150_000, gt=0)
    category_floor: CategoryFloor = CategoryFloor()
    meta_router: MetaRouter = MetaRouter()
    high_risk_review: bool = True
    parallel_worktrees: int = Field(default=4, ge=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if not self.ladder:
            raise ValueError("routing.ladder must not be empty")
        if len(set(self.ladder)) != len(self.ladder):
            raise ValueError("routing.ladder must not repeat an agent")
        for src, dst in self.lateral.items():
            if src == dst:
                raise ValueError(f"routing.lateral.{src} must name a different agent")
        return self


class ReasoningEfforts(_Section):
    """Per-call `reasoning_effort` for local model calls."""

    classifier: ReasoningEffort = "off"
    tier0: ReasoningEffort = "off"
    tier1: ReasoningEffort = "low"


class LocalSettings(_Section):
    """Local model server client settings."""

    max_concurrency: Literal["auto"] | int = "auto"

    @model_validator(mode="after")
    def _check(self) -> Self:
        if isinstance(self.max_concurrency, int) and self.max_concurrency < 1:
            raise ValueError("local.max_concurrency must be 'auto' or >= 1")
        return self


class ClaudeAgent(_Section):
    """Claude Code (`claude -p`) settings. Modes verified against claude 2.1.337."""

    permission_mode: Literal[
        "acceptEdits", "auto", "dontAsk", "plan", "manual", "bypassPermissions"
    ] = "acceptEdits"
    allowed_tools: str = "Read,Edit,Write,Bash(git *),Bash(pytest *)"
    allow_dangerous: bool = False

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.permission_mode == "bypassPermissions" and not self.allow_dangerous:
            raise ValueError("agents.claude: bypassPermissions requires allow_dangerous: true")
        return self


class CodexAgent(_Section):
    """Codex CLI (`codex exec`) settings. Values verified against codex-cli 0.174.0."""

    sandbox: Literal["read-only", "workspace-write", "danger-full-access"] = "workspace-write"
    approval: Literal["on-request", "never"] = "never"
    allow_dangerous: bool = False

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.sandbox == "danger-full-access" and not self.allow_dangerous:
            raise ValueError("agents.codex: danger-full-access requires allow_dangerous: true")
        return self


class GoogleAgentSettings(_Section):
    """Antigravity / Gemini CLI settings. Modes verified against agy 1.5.25."""

    mode: Literal["plan", "accept-edits", "auto"] = "plan"
    allow_dangerous: bool = False


class Agents(_Section):
    """Per-agent invocation settings."""

    claude: ClaudeAgent = ClaudeAgent()
    codex: CodexAgent = CodexAgent()
    google: GoogleAgentSettings = GoogleAgentSettings()


class Gateway(_Section):
    """Optional LiteLLM gateway (API-key auth only)."""

    enabled: bool = False
    url: str = "http://127.0.0.1:4000"


class Telemetry(_Section):
    """Telemetry storage options."""

    store_text: bool = False


class Config(_Section):
    """The complete, validated agentstack configuration."""

    gpu: GpuMode = GpuMode.AUTO
    engine: EngineName = EngineName.AUTO
    local_model: str = "qwen4-35b-a3b"
    director_model: str = "same"
    google_agent: GoogleAgent = GoogleAgent.AGY
    verify: str | None = None
    confirm_above_usd: float = Field(default=1.0, ge=0)
    budgets: Budgets = Budgets()
    privacy: Privacy = Privacy()
    routing: Routing = Routing()
    reasoning_effort: ReasoningEfforts = ReasoningEfforts()
    local: LocalSettings = LocalSettings()
    agents: Agents = Agents()
    gateway: Gateway = Gateway()
    telemetry: Telemetry = Telemetry()
    trusted_repos: list[Path] = Field(default_factory=list)

    @field_validator("trusted_repos")
    @classmethod
    def _trusted_paths(cls, paths: list[Path]) -> list[Path]:
        expanded = [path.expanduser() for path in paths]
        if any(not path.is_absolute() for path in expanded):
            raise ValueError("trusted_repos entries must be absolute paths")
        return [path.resolve() for path in expanded]

    def is_repo_trusted(self, project_dir: Path) -> bool:
        """Match an exact canonical repository path from the user's global trust list."""
        return project_dir.resolve() in self.trusted_repos


class ConfigError(ValueError):
    """A configuration file could not be read or parsed."""


def deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """Return a new dict: `override` merged into `base`, recursing into nested mappings."""
    merged: dict[str, Any] = dict(base)
    for key, value in override.items():
        current = merged.get(key)
        if isinstance(current, Mapping) and isinstance(value, Mapping):
            merged[key] = deep_merge(current, value)
        else:
            merged[key] = value
    return merged


def read_yaml_mapping(path: Path) -> dict[str, Any]:
    """Read a YAML file that must contain a mapping; a missing or empty file yields `{}`."""
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: invalid YAML: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: top level must be a mapping")
    return data


def load_config(
    project_dir: Path | None = None,
    overrides: Mapping[str, Any] | None = None,
    global_path: Path = GLOBAL_CONFIG_PATH,
) -> Config:
    """Load the effective config: defaults < global file < project file < `overrides`.

    `overrides` holds CLI flag values as a nested mapping (for example `{"gpu": "mlx"}`).
    """
    layered: dict[str, Any] = read_yaml_mapping(global_path)
    if project_dir is not None:
        project = read_yaml_mapping(project_dir / PROJECT_CONFIG_NAME)
        if "trusted_repos" in project:
            raise ConfigError("trusted_repos is allowed only in the global configuration")
        layered = deep_merge(layered, project)
    if overrides:
        if "trusted_repos" in overrides:
            raise ConfigError("trusted_repos is allowed only in the global configuration")
        layered = deep_merge(layered, overrides)
    return Config.model_validate(layered)
