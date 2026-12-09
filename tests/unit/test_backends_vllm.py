import json
from pathlib import Path

import pytest

from agentstack.backends import vllm_cuda
from agentstack.backends.base import BackendError
from agentstack.backends.vllm_cuda import VllmBackend

REF = "Qwen/Qwen4-35B-A3B-FP8"


def _backend(tmp_path: Path) -> VllmBackend:
    return VllmBackend(REF, tmp_path, download_gb=39.7)


def test_docker_command_runs_the_qwen4_image_with_gpus(tmp_path: Path) -> None:
    argv = _backend(tmp_path).command()
    assert argv[1:3] == ["run", "--rm"]
    assert argv[argv.index("--gpus") + 1] == "all"
    assert "vllm/vllm-openai:qwen4" in argv
    assert argv[argv.index("--model") + 1] == REF


def test_container_is_published_on_loopback_only(tmp_path: Path) -> None:
    argv = _backend(tmp_path).command()
    assert argv[argv.index("-p") + 1] == "127.0.0.1:8000:8000"


def test_section_2_flags_are_passed_exactly(tmp_path: Path) -> None:
    argv = _backend(tmp_path).command()
    flags = argv[argv.index("--model") + 2 :]
    assert flags[:9] == [
        "--trust-remote-code",
        "--enable-prefix-caching",
        "--max-model-len", "auto",
        "--enable-auto-tool-choice",
        "--tool-call-parser", "qwen4",
        "--reasoning-parser", "qwen4",
    ]  # fmt: skip
    assert flags[9] == "--speculative-config"
    assert json.loads(flags[10]) == {
        "method": "mtp",
        "num_speculative_tokens": 3,
        "index_share_for_mtp_iteration": True,
    }
    assert len(flags) == 11


def test_reasoning_effort_goes_through_chat_template_kwargs(tmp_path: Path) -> None:
    assert _backend(tmp_path).reasoning_params("low") == {
        "chat_template_kwargs": {"reasoning_effort": "low"}
    }


def test_missing_docker_is_a_clear_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vllm_cuda.shutil, "which", lambda _n: None)
    with pytest.raises(BackendError, match="docker is required"):
        _backend(tmp_path).pending_downloads()


def test_image_and_weights_are_listed_when_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vllm_cuda.shutil, "which", lambda _n: "/usr/bin/docker")
    monkeypatch.setattr(VllmBackend, "_image_present", lambda self: False)
    monkeypatch.setattr(vllm_cuda, "HF_CACHE", tmp_path / "hf")
    image, weights = _backend(tmp_path).pending_downloads()
    assert image.argv is not None
    assert image.argv[1:] == ["pull", "vllm/vllm-openai:qwen4"]
    assert weights.argv is None
    assert weights.size_gb == 39.7


def test_nothing_pending_when_image_and_weights_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "hf"
    (cache / "models--Qwen--Qwen4-35B-A3B-FP8").mkdir(parents=True)
    monkeypatch.setattr(vllm_cuda.shutil, "which", lambda _n: "/usr/bin/docker")
    monkeypatch.setattr(VllmBackend, "_image_present", lambda self: True)
    monkeypatch.setattr(vllm_cuda, "HF_CACHE", cache)
    assert _backend(tmp_path).pending_downloads() == []


def test_stop_stops_the_named_container(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(vllm_cuda.subprocess, "run", lambda argv, **_kw: calls.append(argv))
    monkeypatch.setattr(vllm_cuda.shutil, "which", lambda _n: "/usr/bin/docker")
    _backend(tmp_path).stop()
    assert calls == [["/usr/bin/docker", "stop", "agentstack-vllm"]]
