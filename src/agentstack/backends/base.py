"""Shared machinery for local inference backends (§5.3).

A backend builds one command line; this base class launches it detached, records it in
`<state_dir>/backend.json`, logs to `<state_dir>/logs/backend.log`, and checks health through
`GET /v1/models`. Backends bind only to 127.0.0.1:8000.
"""

import json
import os
import signal
import subprocess
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel

HOST = "127.0.0.1"
PORT = 8000
ENDPOINT = f"http://{HOST}:{PORT}/v1"


def top_level_effort(effort: str) -> dict[str, Any]:
    """Mapper: `reasoning_effort` as a top-level request field."""
    return {"reasoning_effort": effort}


def template_kwargs_effort(effort: str) -> dict[str, Any]:
    """Mapper: `reasoning_effort` passed to the chat template (vLLM, llama.cpp style)."""
    return {"chat_template_kwargs": {"reasoning_effort": effort}}


ALTERNATIVE_MAPPERS: dict[str, Callable[[str], dict[str, Any]]] = {
    "top_level": top_level_effort,
    "template_kwargs": template_kwargs_effort,
}


class BackendError(RuntimeError):
    """A backend could not be started, stopped or reached."""


class Download(BaseModel):
    """Something `up` must fetch before serving; the user must consent to it first."""

    description: str
    size_gb: float
    argv: list[str] | None = None
    env: dict[str, str] = {}


def run_download(download: Download) -> None:
    """Run a download step that has an argv; raises `BackendError` if it fails."""
    if download.argv is None:
        return
    try:
        subprocess.run(download.argv, env={**os.environ, **download.env}, check=True)  # noqa: S603
    except (OSError, subprocess.CalledProcessError) as exc:
        raise BackendError(f"{download.description} failed: {exc}") from exc


class BackendBase(ABC):
    """Common start/stop/health logic; subclasses supply the command and model facts."""

    name: str
    pull_after_start = False  # True when downloads need the server running (Ollama)
    model_download_allowed = False  # set only after consent for an automatic model download

    def __init__(self, ref: str, state_dir: Path = Path(".agentstack"), download_gb: float = 0.0):
        self.ref = ref
        self.state_dir = state_dir
        self.download_gb = download_gb
        self._proc: subprocess.Popen[bytes] | None = None

    # -- to implement ---------------------------------------------------------------------

    @abstractmethod
    def command(self) -> list[str]:
        """Return the argv that serves the model in the foreground on 127.0.0.1:8000."""

    def env(self) -> dict[str, str]:
        """Return extra environment variables for the server process."""
        return {}

    def reasoning_params(self, effort: str) -> dict[str, Any]:
        """Return request-body fields that set `reasoning_effort` for this backend."""
        return template_kwargs_effort(effort)

    def pending_downloads(self) -> list[Download]:
        """Return downloads still needed (empty if the model is already present)."""
        return []

    # -- Backend protocol -----------------------------------------------------------------

    @property
    def log_path(self) -> Path:
        """Where the server's stdout and stderr go."""
        return self.state_dir / "logs" / "backend.log"

    @property
    def state_path(self) -> Path:
        """The record of the process this backend started."""
        return self.state_dir / "backend.json"

    def endpoint(self) -> str:
        """Return the OpenAI-compatible base URL."""
        return ENDPOINT

    def model_id(self) -> str:
        """Return the model name to send in chat-completion requests."""
        return self.ref

    def start(self) -> None:
        """Launch the server detached; refuses if one of ours is already running."""
        if self.running():
            raise BackendError(f"{self.name} is already running (see {self.state_path})")
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("ab") as log:
            proc = subprocess.Popen(  # noqa: S603
                self.command(),
                env={**os.environ, **self.env()},
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
        self._proc = proc
        self.state_path.write_text(json.dumps({"pid": proc.pid, "backend": self.name}))

    def stop(self) -> None:
        """Stop the server this backend started; a no-op if none is recorded."""
        pid = self._pid()
        if pid is not None:
            self._terminate(pid)
        self.state_path.unlink(missing_ok=True)

    def health(self, client: httpx.Client | None = None) -> bool:
        """Return True if `GET /v1/models` lists `model_id()`."""
        try:
            resp = (client or httpx).get(f"{ENDPOINT}/models", timeout=2.0)
            resp.raise_for_status()
            ids = {m.get("id") for m in resp.json().get("data", [])}
        except (httpx.HTTPError, ValueError, AttributeError):
            return False
        return self.model_id() in ids

    # -- helpers --------------------------------------------------------------------------

    def server_up(self) -> bool:
        """Return True if anything answers `GET /v1/models` (model may not be loaded yet)."""
        try:
            return httpx.get(f"{ENDPOINT}/models", timeout=2.0).status_code < 500
        except httpx.HTTPError:
            return False

    def running(self) -> bool:
        """Return True if the process recorded in the state file is alive."""
        pid = self._pid()
        if pid is None:
            return False
        if not self._alive(pid):
            self.state_path.unlink(missing_ok=True)
            return False
        return True

    def wait_healthy(self, timeout_s: float, sleep: float = 1.0) -> bool:
        """Poll `health()` until it is True or `timeout_s` passes."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.health():
                return True
            time.sleep(sleep)
        return False

    def _pid(self) -> int | None:
        try:
            pid = json.loads(self.state_path.read_text())["pid"]
        except (OSError, ValueError, KeyError):
            return None
        return pid if isinstance(pid, int) else None

    def _alive(self, pid: int) -> bool:
        if self._proc is not None and self._proc.pid == pid:
            return (
                self._proc.poll() is None
            )  # also reaps the child, so it never lingers as a zombie
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def _terminate(self, pid: int, grace_s: float = 10.0) -> None:
        try:
            os.killpg(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            return
        deadline = time.monotonic() + grace_s
        while time.monotonic() < deadline:
            if not self._alive(pid):
                return
            time.sleep(0.1)
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            return
