"""Strict discovery schemas and translation of the six bounded MCP tool inputs."""

from typing import cast

from agentstack.contracts import AGENT_NAMES, SurfaceRequest

PROTOCOLS = ("2025-11-25", "2025-06-18", "2024-11-05")
_TASK: dict[str, object] = {"type": "string", "minLength": 1, "maxLength": 8192}
_ID: dict[str, object] = {"type": "string", "minLength": 1, "maxLength": 64}
_AGENT: dict[str, object] = {"type": ["string", "null"], "enum": [*AGENT_NAMES, None]}
_ARGS: dict[str, dict[str, object]] = {
    "route": {"task": _TASK, "agent": _AGENT, "readonly": {"type": "boolean", "default": False}},
    "delegate": {"task": _TASK, "agent": _AGENT, "readonly": {"type": "boolean", "default": False}},
    "status": {"id": _ID},
    "brief": {"id": _ID},
    "merge": {"id": _ID},
    "stats": {"since": {"type": "string", "maxLength": 16, "default": "7d"}},
}
_REQUIRED = {
    "route": ["task"],
    "delegate": ["task"],
    "status": [],
    "brief": ["id"],
    "merge": ["id"],
    "stats": [],
}
_DESCRIPTIONS = {
    "route": "Plan a route without creating task state or authorizing execution.",
    "delegate": "Run a task through runtime privacy, budget and human approval checks.",
    "status": "Read bounded task status without provider sessions or transcripts.",
    "brief": "Read a task brief only when permitted by the MCP egress policy.",
    "merge": "Merge one verified task after runtime-generated human approval.",
    "stats": "Read existing metadata and token comparisons without running experiments.",
}


def mapping(value: object) -> dict[str, object] | None:
    """Accept only JSON objects with string keys; never coerce lists or scalar metadata."""
    if not isinstance(value, dict) or any(not isinstance(k, str) for k in value):
        return None
    return cast(dict[str, object], value)


def tools_list() -> list[dict[str, object]]:
    """Return discovery metadata; annotations never grant approval or execution authority."""
    return [
        {
            "name": name,
            "description": _DESCRIPTIONS[name],
            "inputSchema": {
                "type": "object",
                "properties": fields,
                "required": _REQUIRED[name],
                "additionalProperties": False,
            },
            "annotations": {
                "readOnlyHint": name not in ("delegate", "merge"),
                "destructiveHint": name == "merge",
                "idempotentHint": name in ("route", "status", "brief", "stats"),
                "openWorldHint": name == "delegate",
            },
        }
        for name, fields in _ARGS.items()
    ]


def tool_request(name: object, arguments: object) -> SurfaceRequest:
    """Translate only declared tool fields; approval, root, command and cap arguments fail."""
    if not isinstance(name, str) or name not in _ARGS:
        raise ValueError("unknown tool")
    args = mapping(arguments)
    if args is None or set(args) - set(_ARGS[name]) or not set(_REQUIRED[name]).issubset(args):
        raise ValueError("invalid arguments")
    for field, value in args.items():
        if field == "readonly":
            if type(value) is not bool:
                raise ValueError("readonly must be a boolean")
        elif field == "agent":
            if value is not None and (not isinstance(value, str) or value not in AGENT_NAMES):
                raise ValueError("invalid agent")
        elif not isinstance(value, str):
            raise ValueError("expected string")
        elif field == "task" and not value.strip():
            raise ValueError("task is required")
        elif field == "since" and len(value) > 16:
            raise ValueError("window exceeds input budget")
    values = {("task_id" if field == "id" else field): value for field, value in args.items()}
    return SurfaceRequest.model_validate({"action": name, **values})
