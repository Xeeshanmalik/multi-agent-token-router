from pathlib import Path

import pytest
import yaml

from agentstack.config import EngineName, GpuMode
from agentstack.hardware import GpuInfo, HardwareInfo
from agentstack.models import (
    DATA_DIR,
    HEADROOM_GB,
    RegistryError,
    load_registry,
    make_plan,
    memory_guard,
    save_measurements,
    select_plan,
)


def _hw(
    *, os: str = "Darwin", arch: str = "arm64", ram: float = 64, free: float = 40,
    gpu: GpuInfo | None = None,
) -> HardwareInfo:  # fmt: skip
    return HardwareInfo(
        os=os, arch=arch, chip="chip", total_ram_gb=ram, free_ram_gb=free, free_disk_gb=500,
        gpu=gpu, engines={}, port_8000_free=True,
    )  # fmt: skip


def _gpu(vram: float, cc: float, free: float | None = None) -> GpuInfo:
    return GpuInfo(name="g", vram_gb=vram, vram_free_gb=free or vram, compute_capability=cc)


@pytest.fixture
def registry():  # type: ignore[no-untyped-def]
    return load_registry(DATA_DIR, user_models=None)


@pytest.mark.parametrize(
    ("hw", "profile"),
    [
        (_hw(ram=64), "mac-48"),
        (_hw(ram=36), "mac-32"),
        (_hw(ram=16), "mac-16"),
        (_hw(os="Linux", arch="x86_64", ram=128, gpu=_gpu(80, 9.0)), "cuda-fp8"),
        (_hw(os="Linux", arch="x86_64", ram=128, gpu=_gpu(80, 8.0)), "cuda-gguf"),
        (_hw(os="Linux", arch="x86_64", ram=128, gpu=_gpu(24, 8.9)), "cuda-gguf"),
        (_hw(os="Linux", arch="x86_64", ram=64), "cpu"),
    ],
)
def test_select_plan_matches_hardware(registry, hw, profile) -> None:  # type: ignore[no-untyped-def]
    assert select_plan(registry, hw).profile_name == profile


def test_gpu_override_none_selects_cpu_profile(registry) -> None:  # type: ignore[no-untyped-def]
    assert select_plan(registry, _hw(ram=64), GpuMode.NONE).profile_name == "cpu"


def test_engine_override_uses_that_variant(registry) -> None:  # type: ignore[no-untyped-def]
    plan = select_plan(registry, _hw(ram=64), engine=EngineName.LLAMACPP)
    assert plan.engine == "llamacpp"
    assert plan.variant.quantization == "Q4_K_M"


def test_engine_without_variant_is_an_error(registry) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(RegistryError, match="no 'vllm' variant"):
        select_plan(registry, _hw(ram=16), engine=EngineName.VLLM)


def test_no_matching_profile_is_an_error(registry) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(RegistryError, match="no profile fits"):
        select_plan(registry, _hw(ram=8))


def test_guard_passes_when_memory_fits(registry) -> None:  # type: ignore[no-untyped-def]
    plan = make_plan(registry, "mac-48")
    assert memory_guard(registry, plan, _hw(free=plan.variant.est_memory_gb + HEADROOM_GB)).ok


def test_guard_refuses_oversize_profile_and_suggests_next_down(registry) -> None:  # type: ignore[no-untyped-def]
    plan = make_plan(registry, "mac-32")
    result = memory_guard(registry, plan, _hw(ram=36, free=20))
    assert not result.ok
    assert result.suggestion is not None
    assert result.suggestion.profile_name == "mac-16"
    assert "mac-16" in result.message
    assert "headroom" in result.message


def test_guard_counts_four_gb_headroom(registry) -> None:  # type: ignore[no-untyped-def]
    plan = make_plan(registry, "mac-32")
    just_short = plan.variant.est_memory_gb + HEADROOM_GB - 0.1
    assert not memory_guard(registry, plan, _hw(free=just_short)).ok


def test_guard_without_smaller_fit_says_so(registry) -> None:  # type: ignore[no-untyped-def]
    result = memory_guard(registry, make_plan(registry, "mac-32"), _hw(free=3))
    assert not result.ok
    assert result.suggestion is None
    assert "No smaller profile fits" in result.message


def test_guard_checks_free_vram_for_cuda(registry) -> None:  # type: ignore[no-untyped-def]
    hw = _hw(os="Linux", arch="x86_64", ram=256, free=200, gpu=_gpu(48, 8.9, free=30))
    result = memory_guard(registry, make_plan(registry, "cuda-fp8"), hw)
    assert not result.ok
    assert result.available_gb == 30


def test_vllm_plan_uses_fp8_checkpoint(registry) -> None:  # type: ignore[no-untyped-def]
    assert make_plan(registry, "cuda-fp8").variant.ref == "Qwen/Qwen4-35B-A3B-FP8"


def test_user_overlay_merges_measurements(tmp_path: Path) -> None:
    overlay = tmp_path / "models.yaml"
    save_measurements(overlay, "qwen4-35b-a3b", "ollama", 41.234, 1.2)
    variant = load_registry(DATA_DIR, overlay).variant("qwen4-35b-a3b", "ollama")
    assert variant.tok_s == 41.23
    assert variant.classifier_latency_s == 1.2
    assert variant.ref == "qwen4:35b-a3b-nvfp4"


def test_save_measurements_keeps_earlier_entries(tmp_path: Path) -> None:
    overlay = tmp_path / "models.yaml"
    save_measurements(overlay, "qwen4-35b-a3b", "ollama", 40, 1.0)
    save_measurements(overlay, "qwen35-9b", "ollama", 90, 0.5)
    assert set(yaml.safe_load(overlay.read_text())["models"]) == {"qwen4-35b-a3b", "qwen35-9b"}


def test_unknown_fallback_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "models.yaml").write_text((DATA_DIR / "models.yaml").read_text())
    (tmp_path / "profiles.yaml").write_text(
        "profiles:\n  p: {platform: cpu, engine: llamacpp, model: qwen35-9b,"
        " context_cap: 1, fallback: nope}\n"
    )
    with pytest.raises(RegistryError, match="unknown fallback"):
        load_registry(tmp_path, user_models=None)
