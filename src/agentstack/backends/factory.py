"""Build the backend that matches a resolved `Plan`."""

import json
from pathlib import Path

from agentstack.backends.base import BackendBase, BackendError
from agentstack.backends.llamacpp import LlamaCppBackend
from agentstack.backends.mlx_vlm import MlxVlmBackend
from agentstack.backends.ollama_mlx import OllamaBackend
from agentstack.backends.vllm_cuda import VllmBackend
from agentstack.models import Plan


def build_backend(plan: Plan, state_dir: Path = Path(".agentstack")) -> BackendBase:
    """Return the backend for `plan.engine`, configured with the plan's model reference."""
    ref, size = plan.variant.ref, plan.variant.download_gb
    match plan.engine:
        case "ollama":
            return OllamaBackend(ref, state_dir, size)
        case "vllm":
            return VllmBackend(ref, state_dir, size)
        case "llamacpp":
            return LlamaCppBackend(ref, state_dir, size, plan.profile.context_cap)
        case "mlx_vlm":
            return MlxVlmBackend(ref, state_dir, size)
    raise BackendError(f"unknown engine {plan.engine!r}")


_BY_NAME: dict[str, type[BackendBase]] = {
    "ollama": OllamaBackend,
    "vllm": VllmBackend,
    "llamacpp": LlamaCppBackend,
    "mlx_vlm": MlxVlmBackend,
}


def backend_from_state(state_dir: Path = Path(".agentstack")) -> BackendBase | None:
    """Return a backend able to stop the process recorded in `backend.json`, if any."""
    try:
        name = json.loads((state_dir / "backend.json").read_text())["backend"]
    except (OSError, ValueError, KeyError):
        return None
    cls = _BY_NAME.get(name)
    return cls("", state_dir) if cls else None
