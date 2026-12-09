import json
import os
import sys
from pathlib import Path

import httpx
import pytest

from agentstack.backends.base import (
    ENDPOINT,
    BackendBase,
    BackendError,
    Download,
    run_download,
)
from agentstack.backends.factory import backend_from_state, build_backend
from agentstack.backends.mlx_vlm import MlxVlmBackend
from agentstack.config import EngineName
from agentstack.contracts import Backend
from agentstack.hardware import GpuInfo, HardwareInfo
from agentstack.models import DATA_DIR, load_registry, make_plan, select_plan


class SleepBackend(BackendBase):
    name = "sleeper"

    def command(self) -> list[str]:
        return [sys.executable, "-c", "import time; time.sleep(60)"]


def _models_client(ids: list[str]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == f"{ENDPOINT}/models"
        return httpx.Response(200, json={"data": [{"id": i} for i in ids]})

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_endpoint_is_loopback_port_8000(tmp_path: Path) -> None:
    assert SleepBackend("m", tmp_path).endpoint() == "http://127.0.0.1:8000/v1"


def test_backend_satisfies_protocol(tmp_path: Path) -> None:
    assert isinstance(SleepBackend("m", tmp_path), Backend)


def test_health_true_when_model_listed(tmp_path: Path) -> None:
    assert SleepBackend("m", tmp_path).health(_models_client(["m", "other"]))


def test_health_false_when_model_missing(tmp_path: Path) -> None:
    assert not SleepBackend("m", tmp_path).health(_models_client(["other"]))


def test_health_false_when_server_unreachable(tmp_path: Path) -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    client = httpx.Client(transport=httpx.MockTransport(boom))
    assert not SleepBackend("m", tmp_path).health(client)


def test_start_records_pid_and_logs_under_state_dir(tmp_path: Path) -> None:
    backend = SleepBackend("m", tmp_path)
    backend.start()
    try:
        assert backend.running()
        assert backend.log_path == tmp_path / "logs" / "backend.log"
        assert backend.log_path.exists()
        assert json.loads(backend.state_path.read_text())["backend"] == "sleeper"
    finally:
        backend.stop()


def test_start_twice_is_refused(tmp_path: Path) -> None:
    backend = SleepBackend("m", tmp_path)
    backend.start()
    try:
        with pytest.raises(BackendError, match="already running"):
            backend.start()
    finally:
        backend.stop()


def test_stop_kills_process_group_and_clears_state(tmp_path: Path) -> None:
    backend = SleepBackend("m", tmp_path)
    backend.start()
    pid = json.loads(backend.state_path.read_text())["pid"]
    backend.stop()
    assert not backend.state_path.exists()
    assert not backend.running()
    with pytest.raises(ProcessLookupError):
        os.killpg(pid, 0)


def test_stop_without_state_is_a_noop(tmp_path: Path) -> None:
    SleepBackend("m", tmp_path).stop()


def test_stale_state_is_cleared_by_running(tmp_path: Path) -> None:
    backend = SleepBackend("m", tmp_path)
    backend.state_path.write_text(json.dumps({"pid": 2**22 + 12345, "backend": "sleeper"}))
    assert not backend.running()
    assert not backend.state_path.exists()


def test_run_download_without_argv_does_nothing() -> None:
    run_download(Download(description="weights", size_gb=1))


def test_run_download_failure_raises_backend_error() -> None:
    bad = Download(
        description="pull", size_gb=1, argv=[sys.executable, "-c", "raise SystemExit(2)"]
    )
    with pytest.raises(BackendError, match="pull failed"):
        run_download(bad)


def test_factory_builds_each_engine() -> None:
    registry = load_registry(DATA_DIR, user_models=None)
    hw = HardwareInfo(
        os="Linux", arch="x86_64", chip="c", total_ram_gb=128, free_ram_gb=100,
        free_disk_gb=900, engines={}, port_8000_free=True,
        gpu=GpuInfo(name="g", vram_gb=80, vram_free_gb=80, compute_capability=9.0),
    )  # fmt: skip
    names = {
        engine: build_backend(select_plan(registry, hw, engine=engine)).name
        for engine in (EngineName.VLLM, EngineName.LLAMACPP)
    }
    assert names == {EngineName.VLLM: "vllm", EngineName.LLAMACPP: "llamacpp"}
    assert build_backend(make_plan(registry, "mac-48")).name == "ollama"


def test_backend_from_state_restores_by_name(tmp_path: Path) -> None:
    (tmp_path / "backend.json").write_text(json.dumps({"pid": 1, "backend": "vllm"}))
    restored = backend_from_state(tmp_path)
    assert restored is not None
    assert restored.name == "vllm"


def test_backend_from_state_is_none_without_record(tmp_path: Path) -> None:
    assert backend_from_state(tmp_path) is None


def test_mlx_vlm_stub_refuses_to_start(tmp_path: Path) -> None:
    with pytest.raises(BackendError, match="not supported yet"):
        MlxVlmBackend("m", tmp_path).start()
