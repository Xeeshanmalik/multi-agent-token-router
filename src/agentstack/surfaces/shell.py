"""Rich Director REPL using the injected guarded surface facade only."""

from collections.abc import Callable

from rich.console import Console
from rich.text import Text

from agentstack.contracts import ApprovalRequest, SurfaceEvent, SurfaceResponse, SurfaceService
from agentstack.surfaces.shell_parse import HELP, ShellInputError, parse_line
from agentstack.surfaces.shell_render import render_response, safe_text


def run_shell(
    service: SurfaceService,
    *,
    console: Console | None = None,
    read: Callable[[str], str] | None = None,
) -> None:
    """Read tasks until exit, EOF or interruption; runtime callbacks retain all admission rules."""
    out = console or Console()
    reader = read or input
    out.print("Agentstack Director — /help for commands, /exit to close.")

    def approve(request: ApprovalRequest) -> bool:
        out.print(Text(safe_text(request.action, 2000)))
        out.print(Text(safe_text(request.cost, 1000)))
        try:
            return reader("Approve? [y/N] ").strip().casefold() in ("y", "yes")
        except EOFError:
            return False

    def progress(event: SurfaceEvent) -> None:
        out.print(Text(safe_text(f"{event.phase}: {event.message}", 1200)))

    while True:
        try:
            line = reader("agentstack> ")
            if not line.strip():
                continue
            if line.strip() == "/exit":
                return
            if line.strip() == "/help":
                out.print(HELP)
                continue
            request = parse_line(line)
            with out.status("Working…", spinner="dots"):
                response = service.call(request, approve=approve, progress=progress)
            checked = SurfaceResponse.model_validate_json(response.model_dump_json(warnings="none"))
            render_response(out, checked)
        except (EOFError, KeyboardInterrupt):
            out.print("Director closed; task state is retained.")
            return
        except (ShellInputError, ValueError):
            out.print("Invalid request. Enter /help for available commands and limits.")
        except Exception as exc:
            # Runtime errors may carry private task/file/validation input; do not mirror them.
            out.print(f"Request failed ({type(exc).__name__}).")
