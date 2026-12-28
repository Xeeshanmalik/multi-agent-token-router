"""Real initialization and competing process plans over isolated project directories."""

import json
import os
import subprocess
import sys
from pathlib import Path

from agentstack.contracts import InitPlan
from agentstack.onboarding import init_io
from agentstack.onboarding.init import ProjectInitializer


def test_real_project_initialization_preserves_unrelated_source(tmp_path: Path) -> None:
    source = tmp_path / "source.py"
    source.write_text("raise RuntimeError('never import project code')\n")
    (tmp_path / "package.json").write_text('{"scripts":{"test":"exit 42"}}')
    initializer = ProjectInitializer()
    plan = initializer.plan(tmp_path)
    assert plan.suggested_verify == "npm test"
    confirmed = initializer.plan(tmp_path, verify=plan.suggested_verify)
    initializer.apply(confirmed)
    assert source.read_text() == "raise RuntimeError('never import project code')\n"
    assert (tmp_path / "CLAUDE.md").readlink() == Path("AGENTS.md")
    mcp = json.loads((tmp_path / ".mcp.json").read_text())
    assert mcp["mcpServers"]["director"]["args"] == ["mcp"]
    assert initializer.apply(initializer.plan(tmp_path)).written == []


def _writer(plan: InitPlan) -> subprocess.Popen[str]:
    program = """
import json, sys
from agentstack.contracts import InitPlan
from agentstack.onboarding.init import ProjectInitializer
from agentstack.onboarding.init_io import InitError
plan = InitPlan.model_validate_json(sys.stdin.read())
try:
    result = ProjectInitializer().apply(plan)
    print(json.dumps({'ok': True, 'written': result.written}))
except InitError:
    print(json.dumps({'ok': False}))
"""
    return subprocess.Popen(  # noqa: S603 - fixed Python test program, no shell
        [sys.executable, "-c", program],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": str(Path(init_io.__file__).parents[2])},
    )


def test_competing_original_plans_do_not_overwrite_the_winner(tmp_path: Path) -> None:
    initializer = ProjectInitializer()
    plan = initializer.plan(tmp_path, verify="true")
    children = [_writer(plan), _writer(plan)]
    try:
        for child in children:
            assert child.stdin is not None
            child.stdin.write(plan.model_dump_json())
            child.stdin.close()
        results: list[dict[str, object]] = []
        for child in children:
            child.wait(timeout=10)
            assert child.returncode == 0
            assert child.stdout is not None
            results.append(json.loads(child.stdout.read()))
        assert sorted(result["ok"] for result in results) == [False, True]
        assert initializer.apply(initializer.plan(tmp_path)).written == []
        assert (tmp_path / "source.py").exists() is False
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
            for stream in (child.stdout, child.stderr):
                if stream is not None:
                    stream.close()
