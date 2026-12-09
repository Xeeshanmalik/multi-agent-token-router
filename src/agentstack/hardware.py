"""Machine detection (§5.3): OS, chip, memory, GPU, disk, installed engines and port 8000.

Every probe goes through a `Probe` callable (argv -> stdout or None) so tests can feed canned
output; the parsers are pure functions.
"""

import platform
import shutil
import socket
import subprocess
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel

Probe = Callable[[list[str]], str | None]

GB = 1024**3
ENGINE_BINARIES: dict[str, str] = {
    "ollama": "ollama",
    "llama-server": "llama-server",
    "docker": "docker",
    "vllm": "vllm",
}


class GpuInfo(BaseModel):
    """An Nvidia GPU as reported by `nvidia-smi`."""

    name: str
    vram_gb: float
    vram_free_gb: float
    compute_capability: float


class HardwareInfo(BaseModel):
    """What `detect` found on this machine."""

    os: str
    arch: str
    chip: str
    total_ram_gb: float
    free_ram_gb: float
    memory_free_pct: int | None = None
    gpu: GpuInfo | None = None
    free_disk_gb: float
    engines: dict[str, str | None]
    port_8000_free: bool

    @property
    def platform(self) -> str:
        """Return `mlx` (Apple silicon), `cuda` (Nvidia GPU found) or `cpu`."""
        if self.os == "Darwin" and self.arch == "arm64":
            return "mlx"
        return "cuda" if self.gpu else "cpu"


def run_probe(argv: list[str]) -> str | None:
    """Run `argv` (never through a shell) and return stdout, or None if it fails."""
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def parse_vm_stat(text: str) -> float:
    """Return reclaimable GB from macOS `vm_stat` (free, inactive, speculative, purgeable)."""
    page = 4096
    pages: dict[str, int] = {}
    for line in text.splitlines():
        if "page size of" in line:
            page = int(line.split("page size of")[1].split()[0])
        elif ":" in line:
            key, _, value = line.partition(":")
            digits = value.strip().rstrip(".")
            if digits.isdigit():
                pages[key.strip()] = int(digits)
    names = ("Pages free", "Pages inactive", "Pages speculative", "Pages purgeable")
    return sum(pages.get(n, 0) for n in names) * page / GB


def parse_memory_pressure(text: str) -> int | None:
    """Return macOS's system-wide free-memory percentage from `memory_pressure`, if present."""
    for line in text.splitlines():
        if "free percentage" in line:
            return int(line.rsplit(":", 1)[1].strip().rstrip("%"))
    return None


def parse_meminfo(text: str) -> tuple[float, float]:
    """Return (total, available) GB from Linux `/proc/meminfo` text."""
    values: dict[str, float] = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if parts:
            values[key] = float(parts[0]) * 1024 / GB
    return values.get("MemTotal", 0.0), values.get("MemAvailable", 0.0)


def parse_nvidia_smi(text: str) -> GpuInfo | None:
    """Parse `nvidia-smi --query-gpu=name,memory.total,memory.free,compute_cap` CSV (first GPU)."""
    for line in text.strip().splitlines():
        fields = [f.strip() for f in line.split(",")]
        if len(fields) == 4:
            name, total, free, cap = fields
            try:
                return GpuInfo(
                    name=name,
                    vram_gb=float(total.split()[0]) * 1024**2 / GB,
                    vram_free_gb=float(free.split()[0]) * 1024**2 / GB,
                    compute_capability=float(cap),
                )
            except ValueError:
                return None
    return None


def port_is_free(port: int = 8000, host: str = "127.0.0.1") -> bool:
    """Return True if nothing accepts connections on `host:port`."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) != 0


def _memory(system: str, probe: Probe, meminfo: Path) -> tuple[float, float, int | None]:
    if system == "Darwin":
        total = float(probe(["sysctl", "-n", "hw.memsize"]) or 0) / GB
        free = parse_vm_stat(probe(["vm_stat"]) or "")
        pressure = parse_memory_pressure(probe(["memory_pressure"]) or "")
        if pressure is not None:  # macOS's own figure counts compressed and cached pages
            free = total * pressure / 100
        return total, free, pressure
    total, free = parse_meminfo(meminfo.read_text() if meminfo.exists() else "")
    return total, free, None


def detect(
    probe: Probe = run_probe,
    *,
    system: str | None = None,
    arch: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
    disk_path: Path | None = None,
    port_free: Callable[[], bool] = port_is_free,
    meminfo: Path = Path("/proc/meminfo"),
) -> HardwareInfo:
    """Detect the machine; every external dependency is injectable for tests."""
    system = system or platform.system()
    arch = arch or platform.machine()
    total, free, pressure = _memory(system, probe, meminfo)
    chip = (
        (probe(["sysctl", "-n", "machdep.cpu.brand_string"]) or "").strip()
        if (system == "Darwin")
        else platform.processor() or arch
    )
    smi = probe(
        [
            "nvidia-smi",
            "--query-gpu=name,memory.total,memory.free,compute_cap",
            "--format=csv,noheader",
        ]
    )
    return HardwareInfo(
        os=system,
        arch=arch,
        chip=chip or arch,
        total_ram_gb=round(total, 1),
        free_ram_gb=round(free, 1),
        memory_free_pct=pressure,
        gpu=parse_nvidia_smi(smi) if smi else None,
        free_disk_gb=round(shutil.disk_usage(disk_path or Path.home()).free / GB, 1),
        engines={name: which(binary) for name, binary in ENGINE_BINARIES.items()},
        port_8000_free=port_free(),
    )


AGENT_CLIS = ("claude", "codex", "agy", "gemini", "qwen")


class CliInfo(BaseModel):
    """An agent CLI found on PATH (login state needs a real call, so it is not checked)."""

    name: str
    path: str | None
    version: str | None


def detect_agent_clis(
    probe: Probe = run_probe, which: Callable[[str], str | None] = shutil.which
) -> list[CliInfo]:
    """Return install status and `--version` output for each agent CLI."""
    found: list[CliInfo] = []
    for name in AGENT_CLIS:
        path = which(name)
        out = probe([path, "--version"]) if path else None
        version = out.strip().splitlines()[0] if out and out.strip() else None
        found.append(CliInfo(name=name, path=path, version=version))
    return found
