"""M5 CLI composition: explicit onboarding, guarded open, shell, launchers and stdio."""

import os
import shutil
import signal
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import FrameType

import typer

from agentstack.commands import backend
from agentstack.contracts import InitResult
from agentstack.director.runtime_context import repository_root
from agentstack.surfaces.service import RuntimeSurfaceService


@contextmanager
def _working_directory(path: Path) -> Iterator[None]:
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


def initialize(path: Path) -> InitResult:
    """Confirm fresh verification configuration before applying any generated file plan."""
    from agentstack.onboarding.init import ProjectInitializer

    service = ProjectInitializer()
    root = path.resolve()
    plan = service.plan(root)
    fresh = not (root / "agentstack.yaml").exists()
    if fresh:
        selected = plan.suggested_verify
        if selected and typer.confirm(f"Use verification command: {selected}?", default=False):
            verify = selected
        else:
            verify = typer.prompt(
                "Verification command (empty for read-only tasks)", default="", show_default=False
            )
            if not verify and not typer.confirm(
                "Initialize without a verifier (read-only tasks only)?", default=False
            ):
                raise typer.Abort()
        plan = service.plan(root, verify=verify or None)
    result = service.apply(plan)
    for name in result.written:
        typer.echo(f"Wrote {name}")
    for warning in result.warnings:
        typer.echo(warning, err=True)
    if not result.written:
        typer.echo("Project initialization is up to date.")
    elif any(not name.startswith(".agentstack/") for name in result.written):
        typer.echo("Review and commit generated project files before merging task worktrees.")
    return result


def initialize_command(path: Path) -> None:
    """Initialize a project while preserving explicit CLI abort/failure codes."""
    try:
        initialize(path)
    except (typer.Exit, typer.Abort):
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        typer.echo(
            f"Initialization failed ({type(exc).__name__}); "
            "existing unrelated files are preserved.",
            err=True,
        )
        raise typer.Exit(1) from exc


def shell_current() -> None:
    """Open the local REPL; runtime/model services remain lazy until a task is entered."""
    from agentstack.surfaces.shell import run_shell

    try:
        root = repository_root(Path.cwd())
        run_shell(RuntimeSurfaceService(root, channel="terminal"))
    except (typer.Exit, typer.Abort):
        raise
    except (OSError, RuntimeError, ValueError) as exc:
        typer.echo(
            "Shell requires a valid configured repository; use agentstack open PATH.", err=True
        )
        raise typer.Exit(1) from exc


def open_project(path: Path) -> None:
    """Initialize then start the selected backend with existing consent checks and open shell."""
    try:
        root = repository_root(path.resolve())
        with _working_directory(root):
            initialize(root)
            backend.up(gpu=None, engine=None, profile=None, detach=True, yes=False)
            shell_current()
    except (typer.Exit, typer.Abort):
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        typer.echo(f"Open failed ({type(exc).__name__}); inspect project configuration.", err=True)
        raise typer.Exit(1) from exc


def install_launchers() -> None:
    """Generate only project-local launcher scripts and show their setup location."""
    from agentstack.onboarding.launchers import LauncherInstaller

    try:
        root = repository_root(Path.cwd())
        service = LauncherInstaller()
        result = service.apply(
            service.plan(root, command=shutil.which("agentstack") or "agentstack")
        )
        for path in result.written:
            typer.echo(f"Generated {root / path}")
        typer.echo(f"Launcher scripts: {root / '.agentstack/launchers'}")
        typer.echo("Follow the script comments to configure Finder Quick Action or Raycast.")
    except (OSError, ValueError, RuntimeError) as exc:
        typer.echo(f"Launcher generation failed ({type(exc).__name__}).", err=True)
        raise typer.Exit(1) from exc


def serve_mcp() -> None:
    """Run stdio with interrupt cleanup; stdout belongs exclusively to the MCP transport."""
    from agentstack.surfaces.mcp import serve_stdio

    def interrupted(sig: int, frame: FrameType | None) -> None:
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        service = RuntimeSurfaceService(repository_root(Path.cwd()), channel="mcp")
        serve_stdio(service)
    except KeyboardInterrupt:
        raise typer.Exit(130) from None
    except (OSError, ValueError, RuntimeError) as exc:
        typer.echo(f"MCP server failed ({type(exc).__name__}).", err=True)
        raise typer.Exit(1) from exc
    finally:
        signal.signal(signal.SIGTERM, previous)
