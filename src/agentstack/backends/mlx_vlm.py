"""`mlx_vlm.server` backend: a stub. It is not installed on the integration Mac, and its MTP
draft flags are unverified, so `start` refuses with a clear message instead of guessing."""

from agentstack.backends.base import BackendBase, BackendError


class MlxVlmBackend(BackendBase):
    """Placeholder for the mlx_vlm engine (`--engine mlx_vlm`)."""

    name = "mlx_vlm"

    def command(self) -> list[str]:
        """Always raises: the engine is not supported yet."""
        raise BackendError("the mlx_vlm engine is not supported yet; use --engine ollama")
