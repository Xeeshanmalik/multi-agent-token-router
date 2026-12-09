from pathlib import Path

from agentstack.hardware import (
    HardwareInfo,
    detect,
    detect_agent_clis,
    parse_meminfo,
    parse_memory_pressure,
    parse_nvidia_smi,
    parse_vm_stat,
)

VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                                     1000.
Pages active:                                   5000.
Pages inactive:                                 2000.
Pages speculative:                               500.
Pages purgeable:                                 500.
"""


def test_parse_vm_stat_sums_reclaimable_pages() -> None:
    assert parse_vm_stat(VM_STAT) == 4000 * 16384 / 1024**3


def test_parse_memory_pressure_reads_free_percentage() -> None:
    assert parse_memory_pressure("x\nSystem-wide memory free percentage: 65%\n") == 65


def test_parse_memory_pressure_missing_is_none() -> None:
    assert parse_memory_pressure("nothing here") is None


def test_parse_meminfo_returns_total_and_available_gb() -> None:
    total, avail = parse_meminfo("MemTotal: 2097152 kB\nMemAvailable: 1048576 kB\n")
    assert (total, avail) == (2.0, 1.0)


def test_parse_nvidia_smi_reads_first_gpu() -> None:
    gpu = parse_nvidia_smi("NVIDIA H100, 81559 MiB, 80000 MiB, 9.0\n")
    assert gpu is not None
    assert gpu.name == "NVIDIA H100"
    assert round(gpu.vram_gb) == 80
    assert gpu.compute_capability == 9.0


def test_parse_nvidia_smi_garbage_is_none() -> None:
    assert parse_nvidia_smi("No devices were found") is None


def _mac_probe(argv: list[str]) -> str | None:
    outputs = {
        "hw.memsize": str(36 * 1024**3),
        "vm_stat": VM_STAT,
        "memory_pressure": "System-wide memory free percentage: 50%",
        "machdep.cpu.brand_string": "Apple M5 Max\n",
    }
    for key, value in outputs.items():
        if key in argv or key in argv[-1]:
            return value
    return None


def test_detect_mac_uses_memory_pressure_for_free_ram() -> None:
    hw = detect(
        _mac_probe,
        system="Darwin",
        arch="arm64",
        which=lambda _n: None,
        port_free=lambda: True,
    )
    assert (hw.total_ram_gb, hw.free_ram_gb, hw.platform) == (36.0, 18.0, "mlx")
    assert hw.chip == "Apple M5 Max"
    assert hw.gpu is None


def test_detect_linux_with_gpu_is_cuda(tmp_path: Path) -> None:
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal: 67108864 kB\nMemAvailable: 33554432 kB\n")

    def probe(argv: list[str]) -> str | None:
        return "NVIDIA L40S, 46068 MiB, 46000 MiB, 8.9" if argv[0] == "nvidia-smi" else None

    hw = detect(
        probe,
        system="Linux",
        arch="x86_64",
        which=lambda n: "/usr/bin/docker" if n == "docker" else None,
        meminfo=meminfo,
        port_free=lambda: False,
    )
    assert hw.platform == "cuda"
    assert hw.free_ram_gb == 32.0
    assert hw.engines["docker"] == "/usr/bin/docker"
    assert hw.engines["ollama"] is None
    assert hw.port_8000_free is False


def test_platform_is_cpu_without_gpu_on_linux() -> None:
    hw = HardwareInfo(
        os="Linux",
        arch="x86_64",
        chip="x",
        total_ram_gb=32,
        free_ram_gb=16,
        free_disk_gb=100,
        engines={},
        port_8000_free=True,
    )
    assert hw.platform == "cpu"


def test_detect_agent_clis_reports_version_or_missing() -> None:
    clis = detect_agent_clis(
        lambda argv: "2.1.337 (Claude Code)\n" if argv[0] == "/bin/claude" else None,
        lambda n: "/bin/claude" if n == "claude" else None,
    )
    by_name = {c.name: c for c in clis}
    assert by_name["claude"].version == "2.1.337 (Claude Code)"
    assert by_name["codex"].path is None
