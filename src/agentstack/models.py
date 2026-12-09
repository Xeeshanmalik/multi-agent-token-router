"""Model registry, hardware profiles and the memory guard (§5.3).

`data/models.yaml` and `data/profiles.yaml` are data, not code. A user overlay at
`~/.agentstack/models.yaml` (written by `doctor --bench`) is merged over the bundled registry.
"""

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from agentstack.config import GLOBAL_DIR, EngineName, GpuMode, deep_merge, read_yaml_mapping
from agentstack.hardware import HardwareInfo


def _data_dir() -> Path:
    """Locate the bundled registry: inside the wheel, else `<repo>/data` (editable installs)."""
    packaged = Path(__file__).resolve().parent / "data"
    return packaged if packaged.is_dir() else Path(__file__).resolve().parents[2] / "data"


DATA_DIR = _data_dir()
USER_MODELS_PATH = GLOBAL_DIR / "models.yaml"
HEADROOM_GB = 4.0
DEFAULT_MODEL = "qwen4-35b-a3b"


class RegistryError(ValueError):
    """The registry or profile data is inconsistent, or no profile fits."""


class EngineVariant(BaseModel):
    """One model as served by one engine."""

    model_config = ConfigDict(extra="forbid")

    ref: str
    quantization: str
    est_memory_gb: float = Field(gt=0)
    download_gb: float = Field(gt=0)
    digest: str | None = None
    verified: bool = False
    tok_s: float | None = None
    classifier_latency_s: float | None = None


class ModelEntry(BaseModel):
    """A registry entry: model facts plus one variant per engine."""

    model_config = ConfigDict(extra="forbid")

    family: str
    license: str
    max_context: int
    tool_calling: bool
    structured_output: bool
    engines: dict[str, EngineVariant]


class Profile(BaseModel):
    """A hardware class mapped to an engine, a model and a context cap."""

    model_config = ConfigDict(extra="forbid")

    platform: str
    engine: str
    model: str
    context_cap: int
    min_ram_gb: float = 0
    min_vram_gb: float = 0
    min_compute: float = 0
    benchmark_first: bool = False
    fallback: str | None = None


class Registry(BaseModel):
    """Models and profiles, with lookups."""

    models: dict[str, ModelEntry]
    profiles: dict[str, Profile]

    def variant(self, model: str, engine: str) -> EngineVariant:
        """Return the `engine` variant of `model`, or raise RegistryError."""
        try:
            return self.models[model].engines[engine]
        except KeyError:
            raise RegistryError(f"model {model!r} has no {engine!r} variant") from None


class Plan(BaseModel):
    """A chosen profile with its resolved model, engine and context cap."""

    profile_name: str
    profile: Profile
    model: str
    engine: str
    variant: EngineVariant


class GuardResult(BaseModel):
    """Outcome of the memory guard for one plan."""

    ok: bool
    needed_gb: float
    available_gb: float
    message: str
    suggestion: Plan | None = None


def load_registry(
    data_dir: Path = DATA_DIR, user_models: Path | None = USER_MODELS_PATH
) -> Registry:
    """Load bundled models and profiles, overlaying the user's models file when present."""
    models = read_yaml_mapping(data_dir / "models.yaml").get("models", {})
    if user_models is not None:
        models = deep_merge(models, read_yaml_mapping(user_models).get("models", {}))
    profiles = read_yaml_mapping(data_dir / "profiles.yaml").get("profiles", {})
    registry = Registry.model_validate({"models": models, "profiles": profiles})
    for name, profile in registry.profiles.items():
        registry.variant(profile.model, profile.engine)
        if profile.fallback and profile.fallback not in registry.profiles:
            raise RegistryError(f"profile {name!r}: unknown fallback {profile.fallback!r}")
    return registry


def make_plan(
    registry: Registry, name: str, model: str | None = None, engine: str | None = None
) -> Plan:
    profile = registry.profiles[name]
    model, engine = model or profile.model, engine or profile.engine
    return Plan(
        profile_name=name,
        profile=profile,
        model=model,
        engine=engine,
        variant=registry.variant(model, engine),
    )


def _matches(profile: Profile, hw: HardwareInfo, target: str) -> bool:
    if profile.platform != target:
        return False
    if target == "cuda":
        gpu = hw.gpu
        return gpu is not None and (
            gpu.vram_gb >= profile.min_vram_gb and gpu.compute_capability >= profile.min_compute
        )
    return hw.total_ram_gb >= profile.min_ram_gb


def select_plan(
    registry: Registry,
    hw: HardwareInfo,
    gpu: GpuMode = GpuMode.AUTO,
    engine: EngineName = EngineName.AUTO,
    model: str = DEFAULT_MODEL,
) -> Plan:
    """Pick the first profile matching `hw` (or the `gpu` override).

    `engine` and `model` override the profile's choice when that model has such a variant;
    a non-default `model` only applies here, never to the fallbacks the guard proposes.
    """
    target = {GpuMode.MLX: "mlx", GpuMode.CUDA: "cuda", GpuMode.NONE: "cpu"}.get(gpu, hw.platform)
    for name, profile in registry.profiles.items():
        if _matches(profile, hw, target):
            chosen_model = model if model != DEFAULT_MODEL else None
            chosen_engine = None if engine is EngineName.AUTO else engine.value
            return make_plan(registry, name, chosen_model, chosen_engine)
    raise RegistryError(f"no profile fits platform {target!r} with {hw.total_ram_gb} GB RAM")


def memory_guard(registry: Registry, plan: Plan, hw: HardwareInfo) -> GuardResult:
    """Refuse a plan whose estimated memory + 4 GB exceeds free memory; propose the next down.

    CUDA plans are checked against free VRAM, everything else against free RAM.
    """
    needed = plan.variant.est_memory_gb + HEADROOM_GB
    cuda = plan.profile.platform == "cuda" and hw.gpu is not None
    available = hw.gpu.vram_free_gb if cuda and hw.gpu else hw.free_ram_gb
    if needed <= available:
        return GuardResult(
            ok=True,
            needed_gb=needed,
            available_gb=available,
            message=(
                f"{plan.model} ({plan.engine}) needs ~{needed:.1f} GB; {available:.1f} GB free."
            ),
        )
    suggestion: Plan | None = None
    fallback = plan.profile.fallback
    while fallback:
        candidate = make_plan(registry, fallback)
        if candidate.variant.est_memory_gb + HEADROOM_GB <= available:
            suggestion = candidate
            break
        fallback = candidate.profile.fallback
    hint = (
        f"Next profile down that fits: {suggestion.profile_name} "
        f"({suggestion.model} via {suggestion.engine}). Free memory, or run "
        f"`agentstack up --profile {suggestion.profile_name}`."
        if suggestion
        else "No smaller profile fits; free memory or use a cloud-only setup."
    )
    return GuardResult(
        ok=False,
        needed_gb=needed,
        available_gb=available,
        message=(
            f"Refusing {plan.profile_name}: {plan.model} needs ~{needed:.1f} GB "
            f"(estimate + {HEADROOM_GB:.0f} GB headroom) but only {available:.1f} GB is free. "
            f"{hint}"
        ),
        suggestion=suggestion,
    )


def save_measurements(
    path: Path, model: str, engine: str, tok_s: float, classifier_latency_s: float
) -> None:
    """Merge bench results for `model`/`engine` into the user's models overlay at `path`."""
    existing = read_yaml_mapping(path)
    patch = {
        "models": {
            model: {
                "engines": {
                    engine: {"tok_s": round(tok_s, 2), "classifier_latency_s": classifier_latency_s}
                }
            }
        }
    }
    merged = deep_merge(existing, patch)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(merged, sort_keys=True), encoding="utf-8")
