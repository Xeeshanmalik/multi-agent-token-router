import json
from pathlib import Path

import pytest

from agentstack.backends import vllm_cuda
from agentstack.backends.base import BackendError
from agentstack.backends.lifecycle import prepare_downloads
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
    cache = _hf_cache(tmp_path, complete=True)
    monkeypatch.setattr(vllm_cuda.shutil, "which", lambda _n: "/usr/bin/docker")
    monkeypatch.setattr(VllmBackend, "_image_present", lambda self: True)
    monkeypatch.setattr(vllm_cuda, "HF_CACHE", cache)
    assert _backend(tmp_path).pending_downloads() == []


def _hf_cache(tmp_path: Path, complete: bool) -> Path:
    """A Hugging Face cache with one snapshot; `complete=False` leaves it without weights."""
    cache = tmp_path / "hf"
    model = cache / "models--Qwen--Qwen4-35B-A3B-FP8"
    (model / "blobs").mkdir(parents=True)
    (model / "refs").mkdir()
    (model / "refs" / "main").write_text("abc")
    snapshot = model / "snapshots" / "abc"
    snapshot.mkdir(parents=True)
    (snapshot / "config.json").write_text("{}")
    if complete:
        (model / "blobs" / "w1").write_bytes(b"x")
        (snapshot / "model.safetensors").symlink_to(model / "blobs" / "w1")
    return cache


def _weights_pending(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cache: Path) -> bool:
    monkeypatch.setattr(vllm_cuda.shutil, "which", lambda _n: "/usr/bin/docker")
    monkeypatch.setattr(VllmBackend, "_image_present", lambda self: True)
    monkeypatch.setattr(vllm_cuda, "HF_CACHE", cache)
    return bool(_backend(tmp_path).pending_downloads())


def test_bare_model_folder_does_not_skip_the_weights_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "hf"
    (cache / "models--Qwen--Qwen4-35B-A3B-FP8").mkdir(parents=True)
    assert _weights_pending(tmp_path, monkeypatch, cache)


def test_config_only_snapshot_does_not_skip_the_weights_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _weights_pending(tmp_path, monkeypatch, _hf_cache(tmp_path, complete=False))


def test_incomplete_blob_does_not_skip_the_weights_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = _hf_cache(tmp_path, complete=True)
    blobs = cache / "models--Qwen--Qwen4-35B-A3B-FP8" / "blobs"
    (blobs / "w2.incomplete").write_bytes(b"x")
    assert _weights_pending(tmp_path, monkeypatch, cache)


def test_dangling_weights_symlink_does_not_skip_the_weights_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = _hf_cache(tmp_path, complete=True)
    (cache / "models--Qwen--Qwen4-35B-A3B-FP8" / "blobs" / "w1").unlink()
    assert _weights_pending(tmp_path, monkeypatch, cache)


def test_stop_stops_the_named_container(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(vllm_cuda.subprocess, "run", lambda argv, **_kw: calls.append(argv))
    monkeypatch.setattr(vllm_cuda.shutil, "which", lambda _n: "/usr/bin/docker")
    _backend(tmp_path).stop()
    assert calls == [["/usr/bin/docker", "stop", "agentstack-vllm"]]


def test_one_of_two_shards_still_requires_download_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = _hf_cache(tmp_path, complete=False)
    snapshot = cache / "models--Qwen--Qwen4-35B-A3B-FP8" / "snapshots" / "abc"
    (snapshot / "model.safetensors.index.json").write_text(
        json.dumps(
            {
                "weight_map": {
                    "layer1": "model-00001.safetensors",
                    "layer2": "model-00002.safetensors",
                }
            }
        )
    )
    (snapshot / "model-00001.safetensors").write_bytes(b"one")
    assert _weights_pending(tmp_path, monkeypatch, cache)


def test_all_shards_of_the_selected_snapshot_are_reusable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = _hf_cache(tmp_path, complete=False)
    snapshot = cache / "models--Qwen--Qwen4-35B-A3B-FP8" / "snapshots" / "abc"
    (snapshot / "model.safetensors.index.json").write_text(
        json.dumps(
            {
                "weight_map": {
                    "layer1": "model-00001.safetensors",
                    "layer2": "model-00002.safetensors",
                }
            }
        )
    )
    for name in ("model-00001.safetensors", "model-00002.safetensors"):
        (snapshot / name).write_bytes(b"complete")
    assert not _weights_pending(tmp_path, monkeypatch, cache)


def test_complete_old_snapshot_does_not_validate_selected_incomplete_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = _hf_cache(tmp_path, complete=True)
    model = cache / "models--Qwen--Qwen4-35B-A3B-FP8"
    (model / "refs" / "main").write_text("new")
    (model / "snapshots" / "new").mkdir()
    (model / "snapshots" / "new" / "config.json").write_text("{}")
    assert _weights_pending(tmp_path, monkeypatch, cache)


def test_vllm_does_not_implicitly_fetch_images_or_model_updates(tmp_path: Path) -> None:
    argv = _backend(tmp_path).command()
    assert "--pull=never" in argv
    assert "HF_HUB_OFFLINE=1" in argv


def test_only_consented_automatic_model_download_enables_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vllm_cuda.shutil, "which", lambda _n: "/bin/docker")
    monkeypatch.setattr(VllmBackend, "_image_present", lambda self: True)
    monkeypatch.setattr(vllm_cuda, "HF_CACHE", tmp_path / "missing")
    backend = _backend(tmp_path)
    downloads = backend.pending_downloads()
    with pytest.raises(BackendError, match="declined"):
        prepare_downloads(backend, downloads, lambda *_a, **_kw: False, False)
    assert "HF_HUB_OFFLINE=1" in backend.command()
    prepare_downloads(backend, downloads, lambda *_a, **_kw: True, False)
    assert "HF_HUB_OFFLINE=0" in backend.command()
