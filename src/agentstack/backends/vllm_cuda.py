"""vLLM backend for Nvidia GPUs, run through `docker run --gpus all` (§2).

The container publishes only on 127.0.0.1:8000. Weights are fetched by vLLM from Hugging Face on
first start, so they are reported as a consent-gated download without a separate command.
"""

import json
import shutil
import subprocess
from pathlib import Path

from agentstack.backends.base import HOST, PORT, BackendBase, BackendError, Download

IMAGE = "vllm/vllm-openai:qwen4"
CONTAINER = "agentstack-vllm"
IMAGE_SIZE_GB = 10.0  # rough size of the vLLM image layers; shown to the user before pulling
HF_CACHE = Path.home() / ".cache" / "huggingface" / "hub"
SPECULATIVE_CONFIG = {
    "method": "mtp",
    "num_speculative_tokens": 3,
    "index_share_for_mtp_iteration": True,
}
VLLM_FLAGS = [
    "--trust-remote-code",
    "--enable-prefix-caching",
    "--max-model-len", "auto",
    "--enable-auto-tool-choice",
    "--tool-call-parser", "qwen4",
    "--reasoning-parser", "qwen4",
    "--speculative-config", json.dumps(SPECULATIVE_CONFIG),
]  # fmt: skip


class VllmBackend(BackendBase):
    """The `vllm/vllm-openai:qwen4` container serving an FP8 Qwen4 checkpoint."""

    name = "vllm"

    def _docker(self) -> str:
        return shutil.which("docker") or "docker"

    def command(self) -> list[str]:
        """Return the foreground `docker run` argv with the §2 vLLM flags."""
        offline = "0" if self.model_download_allowed else "1"
        return [
            self._docker(), "run", "--rm", "--name", CONTAINER, "--gpus", "all", "--ipc=host",
            "--pull=never", "--env", f"HF_HUB_OFFLINE={offline}",
            "-p", f"{HOST}:{PORT}:8000",
            "-v", f"{HF_CACHE.parent}:/root/.cache/huggingface",
            IMAGE, "--model", self.ref, *VLLM_FLAGS,
        ]  # fmt: skip

    def stop(self) -> None:
        """Stop the container, then the local `docker run` client process."""
        subprocess.run([self._docker(), "stop", CONTAINER], capture_output=True, check=False)  # noqa: S603
        super().stop()

    def _image_present(self) -> bool:
        done = subprocess.run(  # noqa: S603
            [self._docker(), "image", "inspect", IMAGE], capture_output=True, check=False
        )
        return done.returncode == 0

    def _weights_present(self) -> bool:
        """Require every weight of the selected `refs/main` snapshot, never an arbitrary shard."""
        root = HF_CACHE / f"models--{self.ref.replace('/', '--')}"
        if any((root / "blobs").glob("*.incomplete")):
            return False
        try:
            revision = (root / "refs" / "main").read_text().strip()
            if not revision or revision in (".", "..") or any(c in revision for c in "/\\"):
                return False
            snapshot = root / "snapshots" / revision
            if not (snapshot / "config.json").is_file():
                return False
            index = snapshot / "model.safetensors.index.json"
            if index.exists():
                manifest = json.loads(index.read_text())
                weights = manifest.get("weight_map") if isinstance(manifest, dict) else None
                if not isinstance(weights, dict) or not weights:
                    return False
                names = list(weights.values())
            else:
                names = ["model.safetensors"]
            return all(
                isinstance(name, str)
                and Path(name).name == name
                and name.endswith(".safetensors")
                and (snapshot / name).is_file()
                and (snapshot / name).stat().st_size > 0
                for name in names
            )
        except (OSError, ValueError):
            return False

    def pending_downloads(self) -> list[Download]:
        """Return the image pull and the weights download that are still missing."""
        if not shutil.which("docker"):
            raise BackendError("docker is required for the vLLM backend and was not found")
        pending: list[Download] = []
        if not self._image_present():
            pending.append(
                Download(
                    description=f"docker pull {IMAGE}",
                    size_gb=IMAGE_SIZE_GB,
                    argv=[self._docker(), "pull", IMAGE],
                )
            )
        if not self._weights_present():
            pending.append(
                Download(
                    description=f"download {self.ref} weights from Hugging Face on first start",
                    size_gb=self.download_gb,
                )
            )
        return pending
