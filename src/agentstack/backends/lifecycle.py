"""`up` and `down` orchestration: guard, consent, start, download, wait for health."""

import time
from collections.abc import Callable

from rich.console import Console

from agentstack.backends.base import BackendBase, BackendError, Download, run_download
from agentstack.consent import confirm
from agentstack.hardware import port_is_free


def ensure_up(
    backend: BackendBase,
    *,
    yes: bool,
    console: Console,
    ready_timeout_s: float = 600.0,
    consent: Callable[..., bool] = confirm,
    port_free: Callable[[], bool] = port_is_free,
) -> None:
    """Make `backend` serve its model on 127.0.0.1:8000, or raise `BackendError`.

    Nothing is downloaded or pulled unless `consent` approves it, with its size shown first.
    A healthy server already on the port is reused; a foreign process on the port is an error.
    """
    if backend.health():
        console.print(
            f"[green]Already serving {backend.model_id()} at {backend.endpoint()}[/green]"
        )
        return
    if not backend.running():
        if not port_free():
            raise BackendError(
                "port 8000 is in use by another process; stop it or free the port "
                "(a Homebrew `ollama serve` on 11434 is fine)"
            )
        prepare_downloads(
            backend,
            backend.pending_downloads() if not backend.pull_after_start else [],
            consent,
            yes,
        )
        backend.start()
        console.print(f"Started {backend.name}; log: {backend.log_path}")
    _wait_server(backend, ready_timeout_s)
    prepare_downloads(
        backend, backend.pending_downloads() if backend.pull_after_start else [], consent, yes
    )
    if not backend.wait_healthy(ready_timeout_s):
        raise BackendError(f"{backend.model_id()} did not become healthy; see {backend.log_path}")
    console.print(f"[green]Serving {backend.model_id()} at {backend.endpoint()}[/green]")


def _wait_server(backend: BackendBase, timeout_s: float) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if backend.server_up():
            return
        if not backend.running():
            raise BackendError(f"{backend.name} exited early; see {backend.log_path}")
        time.sleep(1.0)
    raise BackendError(f"{backend.name} did not start listening; see {backend.log_path}")


def prepare_downloads(
    backend: BackendBase, downloads: list[Download], consent: Callable[..., bool], yes: bool
) -> None:
    """Approve all downloads before fetching; authorize automatic model fetches explicitly."""
    backend.model_download_allowed = False
    for item in downloads:
        if not consent(item.description, f"~{item.size_gb:.1f} GB download", yes=yes):
            raise BackendError(f"declined: {item.description}")
    for item in downloads:
        run_download(item)
    backend.model_download_allowed = any(item.argv is None for item in downloads)
