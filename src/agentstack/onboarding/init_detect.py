"""Bounded verify-command suggestions from project metadata only; no project code executes."""

import json
import re
import tomllib
from pathlib import Path

from agentstack.onboarding.init_io import InitError, inspect, text


class _MetadataShapeError(ValueError):
    """A relevant Python manifest section has an unexpected container shape."""


def _table(value: object) -> dict[str, object]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise _MetadataShapeError
    return {str(key): item for key, item in value.items()}


def _dependency_list(value: object) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise _MetadataShapeError
    return [item for item in value if isinstance(item, str)]


def _python_tools(data: dict[str, object]) -> set[str]:
    project = _table(data.get("project", {}))
    tools = _table(data.get("tool", {}))
    groups = _table(data.get("dependency-groups", {}))
    dependencies = _dependency_list(project.get("dependencies", []))
    for values in groups.values():
        if not isinstance(values, list):
            raise _MetadataShapeError
        for item in values:
            if isinstance(item, str):
                dependencies.append(item)
            else:
                include = _table(item)
                if set(include) != {"include-group"} or not isinstance(
                    include["include-group"], str
                ):
                    raise _MetadataShapeError
    found: set[str] = set()
    for name in ("pytest", "ruff"):
        if name in tools:
            _table(tools[name])
            found.add(name)
    for dependency in dependencies:
        match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", dependency)
        if match and match[1].lower() in {"pytest", "ruff"}:
            found.add(match[1].lower())
    return found


def candidates(root: Path) -> tuple[list[str], list[str]]:
    """Suggest fixed commands from bounded manifests, labeling malformed metadata safely."""
    found: list[str] = []
    warnings: list[str] = []
    pyproject = inspect(root, "pyproject.toml")
    if pyproject.kind != "missing":
        try:
            data = tomllib.loads(text(pyproject))
            tools = _python_tools(data)
            uv = inspect(root, "uv.lock").kind == "file"
            prefix = "uv run " if uv else ""
            commands = ([prefix + "pytest -q"] if "pytest" in tools else []) + (
                [prefix + "ruff check ."] if "ruff" in tools else []
            )
            if commands:
                found.append(" && ".join(commands))
        except tomllib.TOMLDecodeError:
            warnings.append("pyproject.toml could not be parsed for verify suggestions")
        except _MetadataShapeError:
            warnings.append("pyproject.toml has invalid verify metadata; suggestions skipped")
    package = inspect(root, "package.json")
    if package.kind != "missing":
        try:
            doc = json.loads(text(package))
            scripts = doc.get("scripts", {}) if isinstance(doc, dict) else {}
            test = scripts.get("test") if isinstance(scripts, dict) else None
            if isinstance(test, str) and test.strip():
                found.append("npm test")
        except ValueError:
            warnings.append("package.json could not be parsed for verify suggestions")
    for filename, command in (("Cargo.toml", "cargo test"), ("go.mod", "go test ./...")):
        entry = inspect(root, filename)
        if entry.kind == "file":
            found.append(command)
        elif entry.kind != "missing":
            raise InitError("verify manifest must be a regular file")
    makefile = inspect(root, "Makefile")
    if makefile.kind != "missing" and re.search(r"(?m)^test\s*:", text(makefile)):
        found.append("make test")
    return list(dict.fromkeys(found)), warnings
