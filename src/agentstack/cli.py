"""The `agentstack` command line (§5.1).

Commands not yet built print the milestone that delivers them and exit with code 3, so
scripts can tell "not available yet" apart from success (0), failure (1) and usage errors (2).
"""

from pathlib import Path
from typing import Annotated, NoReturn

import typer
from rich.console import Console

from agentstack import __version__
from agentstack.config import EngineName, GpuMode
from agentstack.contracts import AGENT_NAMES, AgentName

EXIT_NOT_IMPLEMENTED = 3

app = typer.Typer(
    name="agentstack",
    help="Local-first multi-agent director: the cheapest agent that passes verification.",
    no_args_is_help=True,
    add_completion=False,
)
daemon_app = typer.Typer(help="Manage the always-on local model daemon (launchd / systemd --user).")
app.add_typer(daemon_app, name="daemon")

_err = Console(stderr=True)

GpuOpt = Annotated[GpuMode | None, typer.Option("--gpu", help="Accelerator: auto|mlx|cuda|none.")]
EngineOpt = Annotated[EngineName | None, typer.Option("--engine", help="Inference engine.")]
PathArg = Annotated[Path, typer.Argument(help="Repository path.")]


def _not_yet(command: str, milestone: str) -> NoReturn:
    """Report that `command` arrives in `milestone` and exit with EXIT_NOT_IMPLEMENTED."""
    _err.print(
        f"[yellow]agentstack {command}[/yellow] is not built yet; it arrives in {milestone}."
    )
    raise typer.Exit(EXIT_NOT_IMPLEMENTED)


def parse_agent_tag(tag: str | None) -> AgentName | None:
    """Turn an `@agent` tag into an agent name; `None` passes through."""
    if tag is None:
        return None
    name = tag.removeprefix("@")
    for agent in AGENT_NAMES:
        if name == agent:
            return agent
    choices = ", ".join(f"@{a}" for a in AGENT_NAMES)
    raise typer.BadParameter(f"unknown agent {tag!r}; expected one of {choices}")


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"agentstack {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option("--version", callback=_version_callback, is_eager=True, help="Show version."),
    ] = False,
) -> None:
    """Local-first multi-agent director."""


@app.command()
def doctor(
    smoke: Annotated[
        bool, typer.Option(help="Run one tiny task per agent (costs tokens).")
    ] = False,
    bench: Annotated[
        bool, typer.Option(help="Measure local tok/s and classifier latency.")
    ] = False,
) -> None:
    """Report hardware, engines and agent CLIs, and recommend a profile."""
    _not_yet("doctor", "M1 (--smoke in M2)")


@app.command()
def init(path: PathArg = Path(".")) -> None:
    """Set up a repository: agentstack.yaml, AGENTS.md, .mcp.json, .agentstack/."""
    _not_yet("init", "M5")


@app.command()
def up(
    gpu: GpuOpt = None,
    engine: EngineOpt = None,
    detach: Annotated[bool, typer.Option(help="Don't open the Director shell.")] = False,
) -> None:
    """Ensure the local model server is running, then open the Director shell."""
    _not_yet("up", "M1")


@app.command()
def down(
    daemon: Annotated[bool, typer.Option(help="Also stop an installed daemon.")] = False,
) -> None:
    """Stop a backend started by `up`."""
    _not_yet("down", "M1")


@daemon_app.command("install")
def daemon_install(gpu: GpuOpt = None) -> None:
    """Install and load the model daemon bound to 127.0.0.1:8000."""
    _not_yet("daemon install", "M1")


@daemon_app.command("uninstall")
def daemon_uninstall() -> None:
    """Unload and remove the model daemon."""
    _not_yet("daemon uninstall", "M1")


@daemon_app.command("status")
def daemon_status(gpu: GpuOpt = None) -> None:
    """Show whether the model daemon is installed and healthy."""
    _not_yet("daemon status", "M1")


@app.command("open")
def open_repo(path: PathArg) -> None:
    """`init` if needed, then `up`, then the Director shell (used by launchers)."""
    _not_yet("open", "M5")


@app.command("install-launchers")
def install_launchers() -> None:
    """Generate Finder Quick Action and Raycast launchers for `agentstack open`."""
    _not_yet("install-launchers", "M5")


@app.command()
def shell() -> None:
    """Interactive Director REPL."""
    _not_yet("shell", "M5")


@app.command()
def run(
    task: Annotated[str, typer.Argument(help="The task, in plain language.")],
    agent: Annotated[
        str | None, typer.Argument(help="Force an agent: @local|@codex|@google|@claude.")
    ] = None,
    dry_run: Annotated[bool, typer.Option(help="Print the routing decision only.")] = False,
    readonly: Annotated[bool, typer.Option(help="Run without write access.")] = False,
    max_usd: Annotated[float | None, typer.Option(help="Cap spend for this task.", min=0)] = None,
) -> None:
    """Route, run, verify and (if needed) escalate one task."""
    parse_agent_tag(agent)
    _not_yet("run", "M3")


@app.command()
def plan(epic: Annotated[str, typer.Argument(help="The epic to fan out.")]) -> None:
    """Split an epic into parallel subtasks (fan-out)."""
    _not_yet("plan", "M7")


@app.command()
def status(task_id: Annotated[str | None, typer.Argument(metavar="ID")] = None) -> None:
    """Show task states."""
    _not_yet("status", "M3")


@app.command()
def merge(task_id: Annotated[str, typer.Argument(metavar="ID")]) -> None:
    """Merge a passed task's worktree into the current branch (never pushes)."""
    _not_yet("merge", "M3")


@app.command()
def discard(task_id: Annotated[str, typer.Argument(metavar="ID")]) -> None:
    """Drop a task's worktree and branch."""
    _not_yet("discard", "M3")


@app.command()
def stats(
    since: Annotated[str, typer.Option(help="Window, e.g. 7d or 24h.")] = "7d",
    web: Annotated[bool, typer.Option(help="Serve a dashboard on 127.0.0.1.")] = False,
) -> None:
    """Spend, tokens, local share, escalation rate and cost avoided."""
    _not_yet("stats", "M5")


@app.command("eval")
def eval_golden(
    golden: Annotated[Path | None, typer.Option(help="Golden set YAML.")] = None,
    yes: Annotated[bool, typer.Option("--yes", help="Consent to paid agent calls.")] = False,
) -> None:
    """Replay the golden set and report routing accuracy, pass rate and cost."""
    _not_yet("eval", "M6")


@app.command()
def mcp() -> None:
    """Serve the Director over MCP (stdio) for interactive Claude Code."""
    _not_yet("mcp", "M5")
