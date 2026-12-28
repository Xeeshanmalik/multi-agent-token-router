"""The `agentstack` command line (§5.1).

Commands not yet built print the milestone that delivers them and exit with code 3, so
scripts can tell "not available yet" apart from success (0), failure (1) and usage errors (2).
"""

from pathlib import Path
from typing import Annotated, NoReturn

import typer
from rich.console import Console

from agentstack import __version__
from agentstack.commands import backend
from agentstack.commands import director as director_commands
from agentstack.contracts import AGENT_NAMES, AgentName

EXIT_NOT_IMPLEMENTED = 3

app = typer.Typer(
    name="agentstack",
    help="Local-first multi-agent director: the cheapest agent that passes verification.",
    no_args_is_help=True,
    add_completion=False,
)
app.add_typer(backend.app)  # up, down, doctor and the daemon sub-app (M1)

_err = Console(stderr=True)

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
def init(path: PathArg = Path(".")) -> None:
    """Set up a repository: agentstack.yaml, AGENTS.md, .mcp.json, .agentstack/."""
    from agentstack.commands.experience import initialize_command

    initialize_command(path)


@app.command("open")
def open_repo(path: PathArg) -> None:
    """`init` if needed, then `up`, then the Director shell (used by launchers)."""
    from agentstack.commands.experience import open_project

    open_project(path)


@app.command("install-launchers")
def install_launchers() -> None:
    """Generate Finder Quick Action and Raycast launchers for `agentstack open`."""
    from agentstack.commands.experience import install_launchers as generate

    generate()


@app.command()
def shell() -> None:
    """Interactive Director REPL."""
    from agentstack.commands.experience import shell_current

    shell_current()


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
    director_commands.run_task(
        task, parse_agent_tag(agent), dry_run=dry_run, readonly=readonly, max_usd=max_usd
    )


@app.command()
def plan(epic: Annotated[str, typer.Argument(help="The epic to fan out.")]) -> None:
    """Split an epic into parallel subtasks (fan-out)."""
    _not_yet("plan", "M7")


@app.command()
def status(task_id: Annotated[str | None, typer.Argument(metavar="ID")] = None) -> None:
    """Show task states."""
    director_commands.show_status(task_id)


@app.command()
def merge(task_id: Annotated[str, typer.Argument(metavar="ID")]) -> None:
    """Merge a passed task's worktree into the current branch (never pushes)."""
    director_commands.change_workspace(task_id, discard=False)


@app.command()
def discard(task_id: Annotated[str, typer.Argument(metavar="ID")]) -> None:
    """Drop a task's worktree and branch."""
    director_commands.change_workspace(task_id, discard=True)


@app.command()
def stats(
    since: Annotated[str, typer.Option(help="Window, e.g. 7d or 24h.")] = "7d",
    web: Annotated[bool, typer.Option(help="Serve a dashboard on 127.0.0.1.")] = False,
) -> None:
    """Show spend, tokens, routing evidence and recorded baseline/brief comparisons."""
    from agentstack.commands.stats import serve, show
    from agentstack.director.runtime import telemetry_path

    if web:
        serve(since, telemetry_path())
    else:
        show(since, telemetry_path())


@app.command("eval")
def eval_golden(
    golden: Annotated[Path | None, typer.Option(help="Golden set YAML.")] = None,
    yes: Annotated[bool, typer.Option("--yes", help="Consent to paid agent calls.")] = False,
) -> None:
    """Replay the golden set and report routing accuracy, pass rate and cost."""
    from agentstack.commands.evaluate import evaluate

    evaluate(golden, yes)


@app.command()
def mcp() -> None:
    """Serve the Director over MCP (stdio) for interactive Claude Code."""
    from agentstack.commands.experience import serve_mcp

    serve_mcp()
