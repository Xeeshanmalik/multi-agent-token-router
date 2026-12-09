"""llama.cpp `llama-server` backend (GGUF Q4_K_M); the fallback for 24-32 GB cards and Ampere.

`-hf` makes llama-server download the GGUF on first start, so the download is consent-gated
without a separate command. The flags were not checked against `--help` (the binary is not
installed on the integration Mac); verify them on first use.
"""

import shutil
from pathlib import Path

from agentstack.backends.base import HOST, PORT, BackendBase, BackendError, Download

CACHE_DIRS = (
    Path.home() / "Library" / "Caches" / "llama.cpp",
    Path.home() / ".cache" / "llama.cpp",
)


def gguf_cached(ref: str, cache_dirs: tuple[Path, ...] = CACHE_DIRS) -> bool:
    """Return True only if a finished GGUF of exactly `ref` (`org/repo[:quant]`) is cached.

    llama.cpp names cache files `<org>_<repo>_<file>.gguf`. Another model's file, a partial
    download (`.downloadInProgress`) or a different quantization does not count, so those cases
    still ask for consent before `llama-server -hf` downloads anything.
    """
    repo, _, quant = ref.partition(":")
    prefix = repo.replace("/", "_").lower() + "_"
    for directory in cache_dirs:
        if not directory.is_dir():
            continue
        for path in directory.glob("*.gguf"):
            name = path.name.lower()
            if name.startswith(prefix) and quant.lower() in name:
                return True
    return False


class LlamaCppBackend(BackendBase):
    """`llama-server` bound to 127.0.0.1:8000."""

    name = "llamacpp"

    def __init__(
        self,
        ref: str,
        state_dir: Path = Path(".agentstack"),
        download_gb: float = 0.0,
        context: int = 32768,
    ):
        super().__init__(ref, state_dir, download_gb)
        self.context = context

    def command(self) -> list[str]:
        """Return the `llama-server` argv (loopback only, tool-call templates on)."""
        binary = shutil.which("llama-server")
        if binary is None:
            raise BackendError(
                "llama-server not found; install llama.cpp (e.g. brew install llama.cpp)"
            )
        return [
            binary, "-hf", self.ref, "--alias", self.ref, "--host", HOST, "--port", str(PORT),
            "--jinja", "-c", str(self.context), "-ngl", "99",
        ]  # fmt: skip

    def pending_downloads(self) -> list[Download]:
        """Return the GGUF download, which llama-server performs on first start."""
        if gguf_cached(self.ref, CACHE_DIRS):
            return []
        return [
            Download(
                description=f"download {self.ref} (GGUF) on first start",
                size_gb=self.download_gb,
            )
        ]
