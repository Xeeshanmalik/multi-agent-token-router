"""The M4 handoff grants exclusive file patterns and reserves all shared integration."""

import json
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

MANIFEST = Path(__file__).parents[2] / "tasks/m4-ownership.json"


@pytest.mark.parametrize(
    ("path", "owner"),
    [
        ("src/agentstack/context/repomap.py", "B1"),
        ("src/agentstack/context/cache_atomic.py", "B1"),
        ("tests/integration/test_m4_map_dirty.py", "B1"),
        ("src/agentstack/context/brief_tokens.py", "B2"),
        ("src/agentstack/context/state.py", "B2"),
        ("tests/unit/test_m4_context_state_resume.py", "B2"),
        ("src/agentstack/context/select_rg.py", "B3"),
        ("src/agentstack/context/measurement.py", "B3"),
        ("tests/integration/test_m4_measure_pairs.py", "B3"),
        ("src/agentstack/contracts.py", "coordinator"),
        ("src/agentstack/_context_models.py", "coordinator"),
        ("src/agentstack/context/__init__.py", "coordinator"),
        ("src/agentstack/workspace/state.py", "coordinator"),
        ("src/agentstack/telemetry/context_measurements.py", "coordinator"),
        ("src/agentstack/commands/stats.py", "coordinator"),
        ("src/agentstack/director/orchestrator.py", "coordinator"),
        ("tests/integration/test_m4_cli_stats.py", "coordinator"),
    ],
)
def test_representative_paths_have_one_owner(path: str, owner: str) -> None:
    manifest = json.loads(MANIFEST.read_text())
    assigned = [
        name
        for name, spec in manifest["agents"].items()
        if any(fnmatchcase(path, pattern) for pattern in spec["owned"])
    ]
    assert assigned == ([] if owner == "coordinator" else [owner])
    if owner == "coordinator":
        assert any(fnmatchcase(path, p) for p in manifest["coordinator_reserved"])


def test_agent_patterns_never_own_reserved_representatives() -> None:
    manifest = json.loads(MANIFEST.read_text())
    for pattern in manifest["coordinator_reserved"]:
        sample = pattern.replace("**", "example").replace("*", "example")
        assert not any(
            fnmatchcase(sample, owned)
            for spec in manifest["agents"].values()
            for owned in spec["owned"]
        )
    assert manifest["implementation_gate"] == "explicit GO M4 implementation"
