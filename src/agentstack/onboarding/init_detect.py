"""Bounded verify-command suggestions from project metadata only; no project code executes."""

import json
import re
import tomllib
from pathlib import Path

from agentstack.onboarding.init_io import InitError, inspect, text


def candidates(root: Path) -> tuple[list[str], list[str]]:
    """Suggest fixed commands from bounded manifests, labeling malformed metadata safely."""
    found: list[str] = []
    warnings: list[str] = []
    pyproject = inspect(root, "pyproject.toml")
    if pyproject.kind != "missing":
        try:
            data = tomllib.loads(text(pyproject))
            tools = data.get("tool", {})
            dependencies = str(data.get("project", {}).get("dependencies", [])) + str(
                data.get("dependency-groups", {})
            )
            pytest = (isinstance(tools, dict) and "pytest" in tools) or "pytest" in dependencies
            ruff = (isinstance(tools, dict) and "ruff" in tools) or "ruff" in dependencies
            uv = inspect(root, "uv.lock").kind == "file"
            prefix = "uv run " if uv else ""
            commands = ([prefix + "pytest -q"] if pytest else []) + (
                [prefix + "ruff check ."] if ruff else []
            )
            if commands:
                found.append(" && ".join(commands))
        except tomllib.TOMLDecodeError:
            warnings.append("pyproject.toml could not be parsed for verify suggestions")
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
