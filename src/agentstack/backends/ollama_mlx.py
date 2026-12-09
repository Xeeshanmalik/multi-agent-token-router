"""Ollama backend for Macs (default engine for `--gpu mlx`).

Starts its own `ollama serve` on 127.0.0.1:8000. A Homebrew instance on 11434 is never
touched; both share the model store, so a model pulled by either is visible to both.
"""

import shutil
from typing import Any

import httpx

from agentstack.backends.base import HOST, PORT, BackendBase, Download

OLLAMA_HOST = f"{HOST}:{PORT}"
API = f"http://{OLLAMA_HOST}"
EFFORT_MAP = {"xhigh": "high", "high": "high", "low": "low", "off": "none"}


class OllamaBackend(BackendBase):
    """`ollama serve` bound to 127.0.0.1:8000."""

    name = "ollama"
    pull_after_start = True

    def command(self) -> list[str]:
        """Return `ollama serve`."""
        return [shutil.which("ollama") or "ollama", "serve"]

    def env(self) -> dict[str, str]:
        """Bind Ollama to the agentstack port, loopback only."""
        return {"OLLAMA_HOST": OLLAMA_HOST}

    def reasoning_params(self, effort: str) -> dict[str, Any]:
        """Top-level `reasoning_effort`; only `none` disables thinking (checked on qwen3.5:9b).

        On that model `low` and `high` both think; `chat_template_kwargs` is ignored.
        """
        return {"reasoning_effort": EFFORT_MAP[effort]}

    def model_present(self) -> bool:
        """Return True if our server already has the model (`GET /api/tags`)."""
        try:
            tags = httpx.get(f"{API}/api/tags", timeout=3.0).json().get("models", [])
        except (httpx.HTTPError, ValueError):
            return False
        return any(m.get("name") == self.ref for m in tags)

    def pending_downloads(self) -> list[Download]:
        """Return the `ollama pull` step if the model is missing (the server must be up)."""
        if self.model_present():
            return []
        return [
            Download(
                description=f"ollama pull {self.ref}",
                size_gb=self.download_gb,
                argv=[shutil.which("ollama") or "ollama", "pull", self.ref],
                env=self.env(),
            )
        ]
