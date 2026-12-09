"""The prepared M3 handoff gives representative paths exactly one owner."""

import fnmatch
import json
from pathlib import Path

import pytest

MANIFEST = json.loads((Path(__file__).parents[2] / "tasks" / "m3-ownership.json").read_text())


@pytest.mark.parametrize(
    ("path", "owner"),
    [
        ("src/agentstack/director/policy.py", "B1"),
        ("src/agentstack/director/routing_helpers.py", "B1"),
        ("tests/unit/test_m3_routing_privacy.py", "B1"),
        ("src/agentstack/workspace/state.py", "B2"),
        ("src/agentstack/director/budget.py", "B2"),
        ("src/agentstack/telemetry/db_queries.py", "B2"),
        ("tests/integration/test_m3_workspace_merge.py", "B2"),
        ("src/agentstack/director/orchestrator.py", "B3"),
        ("src/agentstack/director/orchestration_helpers.py", "B3"),
        ("tests/integration/test_m3_director_flow.py", "B3"),
    ],
)
def test_agent_paths_are_exclusive(path: str, owner: str) -> None:
    owners = [
        name
        for name, spec in MANIFEST["agents"].items()
        if any(fnmatch.fnmatchcase(path, pattern) for pattern in spec["owned"])
    ]
    assert owners == [owner]
    assert not any(fnmatch.fnmatchcase(path, p) for p in MANIFEST["coordinator_reserved"])


@pytest.mark.parametrize("path", MANIFEST["coordinator_reserved"])
def test_reserved_files_are_not_agent_owned(path: str) -> None:
    assert not any(
        fnmatch.fnmatchcase(path, pattern)
        for spec in MANIFEST["agents"].values()
        for pattern in spec["owned"]
    )
