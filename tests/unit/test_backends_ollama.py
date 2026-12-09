from pathlib import Path

import httpx
import pytest

from agentstack.backends.ollama_mlx import OllamaBackend

REF = "qwen4:35b-a3b-nvfp4"


def _backend(tmp_path: Path) -> OllamaBackend:
    return OllamaBackend(REF, tmp_path, download_gb=22.0)


def test_env_binds_ollama_to_loopback_port_8000(tmp_path: Path) -> None:
    assert _backend(tmp_path).env() == {"OLLAMA_HOST": "127.0.0.1:8000"}


def test_command_is_ollama_serve(tmp_path: Path) -> None:
    argv = _backend(tmp_path).command()
    assert argv[0].endswith("ollama")
    assert argv[1:] == ["serve"]


@pytest.mark.parametrize(
    ("effort", "expected"),
    [("off", "none"), ("low", "low"), ("high", "high"), ("xhigh", "high")],
)
def test_reasoning_effort_is_top_level_field(tmp_path: Path, effort: str, expected: str) -> None:
    assert _backend(tmp_path).reasoning_params(effort) == {"reasoning_effort": expected}


def _tags(monkeypatch: pytest.MonkeyPatch, names: list[str]) -> None:
    def fake_get(url: str, timeout: float) -> httpx.Response:
        assert url == "http://127.0.0.1:8000/api/tags"
        return httpx.Response(200, json={"models": [{"name": n} for n in names]})

    monkeypatch.setattr(httpx, "get", fake_get)


def test_no_pull_needed_when_model_present(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _tags(monkeypatch, [REF])
    assert _backend(tmp_path).pending_downloads() == []


def test_pull_is_listed_with_size_when_model_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tags(monkeypatch, ["other:1b"])
    (pull,) = _backend(tmp_path).pending_downloads()
    assert pull.size_gb == 22.0
    assert pull.argv is not None
    assert pull.argv[1:] == ["pull", REF]
    assert pull.env == {"OLLAMA_HOST": "127.0.0.1:8000"}
