"""Typer sub-app for the local model backend: `up`, `down`, `daemon ...`, `doctor`.

`agentstack.cli` mounts it with `app.add_typer(backend.app)`, so its commands sit at the top
level.
"""

import os
import sys
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from agentstack import models
from agentstack.backends.base import ALTERNATIVE_MAPPERS, BackendBase, BackendError
from agentstack.backends.factory import backend_from_state, build_backend
from agentstack.backends.lifecycle import ensure_up, prepare_downloads
from agentstack.commands.smoke import run_smoke
from agentstack.config import EngineName, GpuMode, load_config
from agentstack.consent import confirm
from agentstack.daemon import DaemonStatus, launchd, systemd
from agentstack.hardware import HardwareInfo, detect, detect_agent_clis
from agentstack.llm.bench import run_bench
from agentstack.models import GuardResult, Plan, Registry

STATE_DIR = Path(".agentstack")

app = typer.Typer(help="Local model backend commands.")
daemon_app = typer.Typer(help="Manage the always-on local model daemon (launchd / systemd --user).")
app.add_typer(daemon_app, name="daemon")

GpuOpt = Annotated[GpuMode | None, typer.Option("--gpu", help="Accelerator: auto|mlx|cuda|none.")]
EngineOpt = Annotated[EngineName | None, typer.Option("--engine", help="Inference engine.")]
ProfileOpt = Annotated[str | None, typer.Option("--profile", help="Force a profile by name.")]
YesOpt = Annotated[bool, typer.Option("--yes", help="Consent to downloads without asking.")]

_out = Console()
_err = Console(stderr=True)


def _resolve(
    gpu: GpuMode | None, engine: EngineName | None, profile: str | None
) -> tuple[Registry, HardwareInfo, Plan, GuardResult]:
    """Detect hardware, pick the plan (or `--profile`) and run the memory guard."""
    cfg = load_config(
        Path.cwd(),
        {k: v.value for k, v in (("gpu", gpu), ("engine", engine)) if v is not None},
    )
    registry = models.load_registry()
    hw = detect()
    try:
        if profile is not None:
            if profile not in registry.profiles:
                raise models.RegistryError(
                    f"unknown profile {profile!r}; choose from {', '.join(registry.profiles)}"
                )
            plan = models.make_plan(registry, profile)
        else:
            plan = models.select_plan(registry, hw, cfg.gpu, cfg.engine, cfg.local_model)
    except models.RegistryError as exc:
        _err.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    return registry, hw, plan, models.memory_guard(registry, plan, hw)


@app.command()
def up(
    gpu: GpuOpt = None,
    engine: EngineOpt = None,
    profile: ProfileOpt = None,
    detach: Annotated[bool, typer.Option(help="Don't open the Director shell.")] = False,
    yes: YesOpt = False,
) -> None:
    """Ensure the local model server is running, then open the Director shell."""
    _, _, plan, guard = _resolve(gpu, engine, profile)
    _out.print(f"Profile [bold]{plan.profile_name}[/bold]: {guard.message}")
    if plan.profile.benchmark_first:
        _out.print(
            "[yellow]This profile is marked 'benchmark first': run `doctor --bench`.[/yellow]"
        )
    if not guard.ok:
        raise typer.Exit(1)
    try:
        ensure_up(build_backend(plan, STATE_DIR), yes=yes, console=_out)
    except BackendError as exc:
        _err.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    if not detach:
        from agentstack.commands.experience import shell_current

        shell_current()


@app.command()
def down(
    daemon: Annotated[bool, typer.Option(help="Also stop an installed daemon.")] = False,
) -> None:
    """Stop a backend started by `up`; an installed daemon is left alone unless `--daemon`."""
    backend = backend_from_state(STATE_DIR)
    if backend is None:
        _out.print("No backend started by `agentstack up` is recorded here.")
    else:
        backend.stop()
        _out.print(f"Stopped {backend.name}.")
    if daemon:
        (launchd.stop if sys.platform == "darwin" else systemd.stop)()
        _out.print("Stopped the model daemon.")


@daemon_app.command("install")
def daemon_install(gpu: GpuOpt = None, engine: EngineOpt = None, yes: YesOpt = False) -> None:
    """Install and load the model daemon bound to 127.0.0.1:8000."""
    _, _, plan, guard = _resolve(gpu, engine, None)
    if not guard.ok:
        _err.print(f"[red]{guard.message}[/red]")
        raise typer.Exit(1)
    backend = build_backend(plan, STATE_DIR)
    try:
        if not backend.pull_after_start:  # the daemon would start these downloads itself
            downloads = backend.pending_downloads()
            if any(item.argv is None for item in downloads):
                raise BackendError(
                    "Cache model weights with `agentstack up` before daemon install."
                )
            prepare_downloads(backend, downloads, confirm, yes)
        argv, env = backend.command(), {"PATH": os.environ.get("PATH", ""), **backend.env()}
        installer = launchd if sys.platform == "darwin" else systemd
        path = installer.install(argv, env)
    except (BackendError, RuntimeError) as exc:
        _err.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    _out.print(f"Installed {path}.")
    if backend.pull_after_start:
        _out.print("The model is not pulled by the daemon: run `agentstack up` once to fetch it.")


@daemon_app.command("uninstall")
def daemon_uninstall() -> None:
    """Unload and remove the model daemon."""
    (launchd.uninstall if sys.platform == "darwin" else systemd.uninstall)()
    _out.print("Daemon removed.")


@daemon_app.command("status")
def daemon_status(gpu: GpuOpt = None) -> None:
    """Show whether the model daemon is installed and healthy."""
    state: DaemonStatus = (launchd.status if sys.platform == "darwin" else systemd.status)()
    _, _, plan, _ = _resolve(gpu, None, None)
    healthy = build_backend(plan, STATE_DIR).health()
    _out.print(
        f"installed={state.installed} loaded={state.loaded} healthy={healthy} ({state.path})"
    )


def _report(hw: HardwareInfo, plan: Plan, guard: GuardResult) -> None:
    table = Table("Item", "Value", show_header=False)
    table.add_row("OS / chip", f"{hw.os} {hw.arch} · {hw.chip}")
    table.add_row("RAM", f"{hw.total_ram_gb} GB total, {hw.free_ram_gb} GB free")
    gpu = (
        f"{hw.gpu.name}, {hw.gpu.vram_gb:.0f} GB, cc {hw.gpu.compute_capability}"
        if hw.gpu
        else "none"
    )
    table.add_row("GPU", gpu)
    table.add_row("Free disk", f"{hw.free_disk_gb} GB")
    table.add_row("Port 8000", "free" if hw.port_8000_free else "in use")
    for name, path in hw.engines.items():
        table.add_row(f"engine: {name}", path or "[red]missing[/red]")
    for cli in detect_agent_clis():
        table.add_row(f"agent: {cli.name}", cli.version or "[red]missing[/red]")
    table.add_row("Recommended", f"{plan.profile_name}: {plan.model} via {plan.engine}")
    table.add_row(
        "Memory guard",
        ("[green]ok[/green] " if guard.ok else "[red]refused[/red] ") + guard.message,
    )
    _out.print(table)
    _out.print("[dim]Use `doctor --smoke` to check adapters with consent.[/dim]")


@app.command()
def doctor(
    smoke: Annotated[
        bool, typer.Option(help="Run one tiny task per agent (costs tokens).")
    ] = False,
    bench: Annotated[
        bool, typer.Option(help="Measure local tok/s and classifier latency.")
    ] = False,
    yes: YesOpt = False,
) -> None:
    """Report hardware, engines and agent CLIs, and recommend a profile."""
    _, hw, plan, guard = _resolve(None, None, None)
    _report(hw, plan, guard)
    if bench:
        target = plan if guard.ok else guard.suggestion
        if target is None:
            _err.print("[red]No profile fits free memory; nothing safe to benchmark.[/red]")
            raise typer.Exit(1)
        if target is not plan:
            _out.print(
                f"Benchmarking {target.profile_name} instead: {plan.profile_name} is refused."
            )
        _bench(target, build_backend(target, STATE_DIR))
    if smoke:
        cfg = load_config(Path.cwd())
        results = run_smoke(
            cfg,
            build_backend(plan, STATE_DIR),
            hw.total_ram_gb,
            STATE_DIR / "runs",
            yes=yes,
            console=_out,
        )
        for result in results:
            _out.print(f"{result.name}: {result.status} ({result.detail})", markup=False)
        if any(result.status in ("failed", "declined") for result in results):
            raise typer.Exit(1)


def _bench(plan: Plan, backend: BackendBase) -> None:
    if not backend.health():
        _err.print("[red]No healthy local model: run `agentstack up` first.[/red]")
        raise typer.Exit(1)
    result = run_bench(backend, ALTERNATIVE_MAPPERS)
    models.save_measurements(
        models.USER_MODELS_PATH, plan.model, plan.engine, result.tok_s, result.classifier_latency_s
    )
    _out.print(
        f"tok/s {result.tok_s:.1f} · classifier {result.classifier_latency_s:.2f}s · "
        f"effective reasoning mapping: {result.reasoning_mapping or 'none found'}"
    )
