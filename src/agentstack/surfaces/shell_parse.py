"""Small Director-shell grammar; no input is executed as a shell command."""

from agentstack.contracts import AGENT_NAMES, AgentName, SurfaceRequest

HELP = (
    "Enter a task, optionally prefixed @local|@codex|@google|@claude.\n"
    "/route TASK  /readonly TASK  /status [ID]  /brief ID  /merge ID\n"
    "/stats [7d|24h]  /help  /exit"
)


class ShellInputError(ValueError):
    """The command cannot be represented by the bounded shell grammar."""


def _task(text: str, *, route: bool = False, readonly: bool = False) -> SurfaceRequest:
    agent: AgentName | None = None
    if text.startswith("@"):
        tag, _, text = text.partition(" ")
        name = tag[1:]
        for allowed in AGENT_NAMES:
            if allowed == name:
                agent = allowed
                break
        if agent is None:
            raise ShellInputError("Unknown agent tag; use @local, @codex, @google or @claude.")
    if not text.strip():
        raise ShellInputError("A task is required.")
    return SurfaceRequest(
        action="route" if route else "delegate", task=text.strip(), agent=agent, readonly=readonly
    )


def parse_line(line: str) -> SurfaceRequest:
    """Parse one plain task or slash command without interpreting quotes or metacharacters."""
    text = line.strip()
    if not text or len(text.encode("utf-8")) > 32768:
        raise ShellInputError("Enter a task of at most 8192 characters.")
    if not text.startswith("/"):
        return _task(text)
    command, _, rest = text.partition(" ")
    rest = rest.strip()
    if command in ("/route", "/readonly"):
        return _task(rest, route=command == "/route", readonly=command == "/readonly")
    if command in ("/status", "/brief", "/merge"):
        if len(rest.split()) > 1:
            raise ShellInputError("This command accepts exactly one task ID.")
        if command != "/status" and not rest:
            raise ShellInputError("A task ID is required.")
        return SurfaceRequest(action=command[1:], task_id=rest or None)
    if command == "/stats":
        if len(rest.split()) > 1:
            raise ShellInputError("Use /stats with one window, e.g. 7d or 24h.")
        return SurfaceRequest(action="stats", since=rest or "7d")
    raise ShellInputError("Unknown command. Enter /help for available commands.")
