from pathlib import Path

import pytest

from agentstack.backends import llamacpp
from agentstack.backends.base import BackendError
from agentstack.backends.llamacpp import LlamaCppBackend

REF = "Qwen/Qwen4-35B-A3B-GGUF:Q4_K_M"


def test_command_binds_loopback_with_alias_and_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(llamacpp.shutil, "which", lambda _n: "/bin/llama-server")
    argv = LlamaCppBackend(REF, tmp_path, 21.0, context=32768).command()
    assert argv[argv.index("--host") + 1] == "127.0.0.1"
    assert argv[argv.index("--port") + 1] == "8000"
    assert argv[argv.index("--alias") + 1] == REF
    assert argv[argv.index("-c") + 1] == "32768"
    assert "--jinja" in argv


def test_missing_binary_is_a_clear_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llamacpp.shutil, "which", lambda _n: None)
    with pytest.raises(BackendError, match="llama-server not found"):
        LlamaCppBackend(REF, tmp_path).command()


def test_download_is_listed_when_no_gguf_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(llamacpp, "CACHE_DIRS", (tmp_path / "none",))
    (item,) = LlamaCppBackend(REF, tmp_path, 21.0).pending_downloads()
    assert item.size_gb == 21.0


GGUF = "Qwen_Qwen4-35B-A3B-GGUF_qwen4-35b-a3b-Q4_K_M.gguf"


def _cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    cache = tmp_path / "cache"
    cache.mkdir()
    for name in names:
        (cache / name).write_bytes(b"x")
    monkeypatch.setattr(llamacpp, "CACHE_DIRS", (cache,))


def test_no_download_when_the_exact_gguf_is_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cache(tmp_path, monkeypatch, GGUF)
    assert LlamaCppBackend(REF, tmp_path).pending_downloads() == []


def test_another_models_gguf_does_not_skip_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cache(tmp_path, monkeypatch, "ggml-org_gemma-3-1b-it-GGUF_gemma-3-1b-it-Q4_K_M.gguf")
    assert LlamaCppBackend(REF, tmp_path, 21.0).pending_downloads() != []


def test_other_quantization_does_not_skip_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cache(tmp_path, monkeypatch, GGUF.replace("Q4_K_M", "Q8_0"))
    assert LlamaCppBackend(REF, tmp_path, 21.0).pending_downloads() != []


def test_partial_download_does_not_skip_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cache(tmp_path, monkeypatch, GGUF + ".downloadInProgress")
    assert LlamaCppBackend(REF, tmp_path, 21.0).pending_downloads() != []
