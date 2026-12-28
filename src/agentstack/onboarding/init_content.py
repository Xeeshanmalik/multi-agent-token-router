"""Deterministic managed project text; unrelated content and configuration remain owned by users."""

import json

import yaml
from pydantic import ValidationError

from agentstack.config import Config
from agentstack.onboarding.init_io import Existing, InitError, text

BEGIN = "<!-- agentstack:begin -->"
END = "<!-- agentstack:end -->"
SECTION = f"""{BEGIN}
## Agentstack Director

Use the project Director MCP server for tier 1-2 implementation and analysis work.
Call `director.route` to preview a route and `director.delegate` to delegate a bounded task.
Use `director.status` and `director.brief` for task state and compact shared context.
Honor approval-required responses; never bypass privacy, verification or budget checks.
The Director uses isolated worktrees. Merge only verified, approved results explicitly.
{END}"""
DIRECTOR: dict[str, object] = {"type": "stdio", "command": "agentstack", "args": ["mcp"]}


def managed_agents(previous: Existing) -> str:
    """Append or refresh exactly one managed section, preserving text outside its markers."""
    old = "" if previous.kind == "missing" else text(previous)
    starts, ends = old.count(BEGIN), old.count(END)
    if starts != ends or starts > 1:
        raise InitError("AGENTS.md has malformed or duplicate managed markers")
    if starts:
        start, end = old.index(BEGIN), old.index(END)
        if start >= end:
            raise InitError("AGENTS.md managed markers are out of order")
        return old[:start] + SECTION + old[end + len(END) :]
    if not old:
        return "# Project agent instructions\n\n" + SECTION + "\n"
    return (
        old
        + ("" if old.endswith("\n\n") else "\n" if old.endswith("\n") else "\n\n")
        + SECTION
        + "\n"
    )


def config_verify(previous: Existing) -> str | None:
    """Validate existing project configuration without loading environment/global files."""
    try:
        data = yaml.safe_load(text(previous))
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise InitError("existing project configuration must be an object")
        return Config.model_validate(data).verify
    except (yaml.YAMLError, ValidationError) as exc:
        raise InitError("existing project configuration is invalid; preserving it") from exc


def fresh_config(verify: str | None) -> str:
    """Only a supplied, confirmed command enters fresh config; None keeps all defaults."""
    if verify is not None and (not verify.strip() or len(verify) > 4000 or "\0" in verify):
        raise InitError("verify must be a bounded nonempty command")
    return yaml.safe_dump({} if verify is None else {"verify": verify}, sort_keys=True)


def mcp_config(previous: Existing) -> str | None:
    """Add a valid Claude project server while preserving existing server/settings values."""
    try:
        data = {} if previous.kind == "missing" else json.loads(text(previous))
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise InitError("existing .mcp.json is invalid; preserving it") from exc
    if not isinstance(data, dict):
        raise InitError("existing .mcp.json must be an object")
    servers = data.get("mcpServers", {})
    if not isinstance(servers, dict):
        raise InitError("existing MCP server settings must be an object")
    if "director" in servers:
        existing = servers["director"]
        if (
            not isinstance(existing, dict)
            or existing.get("command") != "agentstack"
            or existing.get("args") != ["mcp"]
            or existing.get("type", "stdio") != "stdio"
        ):
            raise InitError("existing director MCP entry is owned by another configuration")
        return None
    data["mcpServers"] = {**servers, "director": DIRECTOR}
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def ignored(previous: Existing) -> str:
    """Append an anchored ignore rule once, preserving every existing byte."""
    old = "" if previous.kind == "missing" else text(previous)
    active = [
        line.strip()
        for line in old.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if active and active[-1] in {".agentstack", ".agentstack/", "/.agentstack", "/.agentstack/"}:
        return old
    return old + ("" if not old or old.endswith("\n") else "\n") + "/.agentstack/\n"
