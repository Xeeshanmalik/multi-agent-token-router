from pathlib import Path

import pytest
from rich.console import Console

from agentstack.backends.base import BackendBase, BackendError, Download
from agentstack.backends.lifecycle import ensure_up


class FakeBackend(BackendBase):
    name = "fake"

    def __init__(self, tmp_path: Path, *, healthy: bool = False, downloads: int = 0) -> None:
        super().__init__("m", tmp_path)
        self._healthy = healthy
        self._downloads = downloads
        self.started = False
        self.fetched = 0

    def command(self) -> list[str]:
        return ["true"]

    def health(self, client: object = None) -> bool:  # type: ignore[override]
        return self._healthy or self.started

    def server_up(self) -> bool:
        return self.started

    def running(self) -> bool:
        return self.started

    def start(self) -> None:
        self.started = True

    def pending_downloads(self) -> list[Download]:
        return [Download(description=f"fetch {i}", size_gb=2.5) for i in range(self._downloads)]


def _console() -> Console:
    return Console(quiet=True)


def test_healthy_server_is_reused_without_starting(tmp_path: Path) -> None:
    backend = FakeBackend(tmp_path, healthy=True)
    ensure_up(backend, yes=False, console=_console(), port_free=lambda: False)
    assert not backend.started


def test_foreign_process_on_port_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(BackendError, match="port 8000 is in use"):
        ensure_up(FakeBackend(tmp_path), yes=True, console=_console(), port_free=lambda: False)


def test_declined_download_prevents_start(tmp_path: Path) -> None:
    backend = FakeBackend(tmp_path, downloads=1)
    with pytest.raises(BackendError, match="declined: fetch 0"):
        ensure_up(
            backend, yes=False, console=_console(), consent=lambda *a, **k: False,
            port_free=lambda: True,
        )  # fmt: skip
    assert not backend.started


def test_consent_shows_size_before_download(tmp_path: Path) -> None:
    asked: list[tuple[str, str]] = []

    def consent(action: str, cost: str, *, yes: bool) -> bool:
        asked.append((action, cost))
        return True

    ensure_up(
        FakeBackend(tmp_path, downloads=1), yes=False, console=_console(), consent=consent,
        port_free=lambda: True, ready_timeout_s=5,
    )  # fmt: skip
    assert asked == [("fetch 0", "~2.5 GB download")]


def test_yes_flag_is_forwarded_to_consent(tmp_path: Path) -> None:
    seen: list[bool] = []

    def consent(action: str, cost: str, *, yes: bool) -> bool:
        seen.append(yes)
        return True

    ensure_up(
        FakeBackend(tmp_path, downloads=1), yes=True, console=_console(), consent=consent,
        port_free=lambda: True, ready_timeout_s=5,
    )  # fmt: skip
    assert seen == [True]


def test_start_then_wait_until_healthy(tmp_path: Path) -> None:
    backend = FakeBackend(tmp_path)
    ensure_up(backend, yes=True, console=_console(), port_free=lambda: True, ready_timeout_s=5)
    assert backend.started
