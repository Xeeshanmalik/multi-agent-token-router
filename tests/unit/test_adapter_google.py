"""Google adapter: argv mapping, fixture parsing, error classification (no real CLI)."""

import subprocess
from pathlib import Path

import pytest

from agentstack.adapters import _common as common
from agentstack.adapters.google import GoogleAdapter
from agentstack.config import GoogleAgent, GoogleAgentSettings
from agentstack.contracts import Adapter, TaskSpec

FIXTURES = Path(__file__).parents[1] / "fixtures" / "cli_outputs"
TASK = TaskSpec(id="t1", text="add a docstring to add()")


class Stub:
    """Replaces `run_process`, returning a canned `ProcessOutput` and recording the argv."""

    def __init__(self, stdout: str = "", stderr: str = "", rc: int = 0, timed_out: bool = False):
        self.proc = common.ProcessOutput(rc, stdout, stderr, 0.5, timed_out)
        self.argv: list[str] = []

    def __call__(self, argv: list[str], cwd: Path, timeout_s: float, env: object = None):
        self.argv = argv
        return self.proc


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True)  # noqa: S603, S607
    return path


def run(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    stub: Stub,
    adapter: GoogleAdapter | None = None,
    readonly: bool = False,
    resume: str | None = None,
):
    monkeypatch.setattr(common, "run_process", stub)
    ad = adapter or GoogleAdapter(runs_dir=repo.parent / "runs")
    return ad.run(TASK, repo, readonly, resume)


def test_satisfies_adapter_protocol() -> None:
    assert isinstance(GoogleAdapter(), Adapter)


def test_agy_success_fixture(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stub = Stub((FIXTURES / "agy" / "success.json").read_text())
    result = run(repo, monkeypatch, stub)
    assert result.ok
    assert result.error_kind == "none"
    assert result.summary == "ok"
    assert result.session_id == "00000000-0000-0000-0000-000000000001"
    assert (result.tokens_in, result.tokens_out) == (13288, 271)


def test_agy_response_only_fixture_falls_back_to_response(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub = Stub((FIXTURES / "agy" / "success_response_only.json").read_text())
    result = run(repo, monkeypatch, stub)
    assert result.ok
    assert result.summary == "Added docstring to add()."


def test_non_success_status_is_an_error(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stub = Stub('{"status": "ERROR", "response": "quota exceeded"}')
    assert run(repo, monkeypatch, stub).error_kind == "rate_limit"


def test_agy_response_as_object(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stub = Stub((FIXTURES / "agy" / "success_object.json").read_text())
    assert run(repo, monkeypatch, stub).ok


def test_missing_structured_result_is_schema_error(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub = Stub((FIXTURES / "agy" / "bad_schema.json").read_text())
    result = run(repo, monkeypatch, stub)
    assert not result.ok
    assert result.error_kind == "schema"


def test_readonly_argv_uses_plan_and_sandbox(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stub = Stub((FIXTURES / "agy" / "success.json").read_text())
    run(repo, monkeypatch, stub, readonly=True)
    argv = stub.argv
    assert argv[argv.index("--mode") + 1] == "plan"
    assert "--sandbox" in argv
    assert argv[argv.index("--output-format") + 1] == "json"
    assert "--json-schema" in argv


def test_write_argv_uses_accept_edits_even_if_config_says_plan(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub = Stub((FIXTURES / "agy" / "success.json").read_text())
    run(repo, monkeypatch, stub, readonly=False)
    assert stub.argv[stub.argv.index("--mode") + 1] == "accept-edits"


def test_auto_mode_and_model_and_resume_flags(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stub = Stub((FIXTURES / "agy" / "success.json").read_text())
    adapter = GoogleAdapter(
        settings=GoogleAgentSettings(mode="auto"), model="m-1", runs_dir=repo.parent / "runs"
    )
    run(repo, monkeypatch, stub, adapter, resume="conv-9")
    argv = stub.argv
    assert argv[argv.index("--mode") + 1] == "auto"
    assert argv[argv.index("--model") + 1] == "m-1"
    assert argv[argv.index("--conversation") + 1] == "conv-9"
    assert "--dangerously-skip-permissions" not in argv


@pytest.mark.parametrize(
    ("fixture", "kind"),
    [
        ("error_unknown_model.stderr.txt", "crash"),
        ("error_rate_limit.stderr.txt", "rate_limit"),
        ("error_auth.stderr.txt", "auth"),
    ],
)
def test_error_classification(
    repo: Path, monkeypatch: pytest.MonkeyPatch, fixture: str, kind: str
) -> None:
    stub = Stub(stderr=(FIXTURES / "agy" / fixture).read_text(), rc=1)
    result = run(repo, monkeypatch, stub)
    assert not result.ok
    assert result.error_kind == kind


def test_unknown_model_is_named_in_summary(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stub = Stub(stderr=(FIXTURES / "agy" / "error_unknown_model.stderr.txt").read_text(), rc=1)
    adapter = GoogleAdapter(model="nope-1", runs_dir=repo.parent / "runs")
    assert "unknown model slug: nope-1" in run(repo, monkeypatch, stub, adapter).summary


def test_timeout_is_classified(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result = run(repo, monkeypatch, Stub(rc=-2, timed_out=True))
    assert result.error_kind == "timeout"


def test_files_changed_comes_from_git(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (repo / "claimed_nothing.py").write_text("x = 1\n")
    stub = Stub((FIXTURES / "agy" / "success_response_only.json").read_text())  # claims "a.py"
    assert run(repo, monkeypatch, stub).files_changed == ["claimed_nothing.py"]


def test_raw_output_is_saved(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stub = Stub("out-text", "err-text")
    result = run(repo, monkeypatch, stub)
    assert (result.raw_path / "stdout.txt").read_text() == "out-text"
    assert (result.raw_path / "stderr.txt").read_text() == "err-text"


def test_gemini_argv_and_fenced_result(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stub = Stub((FIXTURES / "gemini" / "success.json").read_text())
    adapter = GoogleAdapter(agent=GoogleAgent.GEMINI, runs_dir=repo.parent / "runs")
    result = run(repo, monkeypatch, stub, adapter, readonly=True)
    assert stub.argv[0] == "gemini"
    assert stub.argv[stub.argv.index("--output-format") + 1] == "json"
    assert result.ok
    assert (result.tokens_in, result.tokens_out) == (900, 200)


def test_known_google_model_gets_a_token_cost_estimate(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub = Stub((FIXTURES / "gemini" / "success.json").read_text())
    adapter = GoogleAdapter(
        agent=GoogleAgent.GEMINI, model="gemini-3.5-flash-lite", runs_dir=repo.parent / "runs"
    )
    result = run(repo, monkeypatch, stub, adapter, readonly=True)
    assert result.cost_usd == pytest.approx((900 * 0.3 + 200 * 2.5) / 1_000_000)


def test_prompt_points_at_brief_without_inlining_it(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brief = repo / ".agentstack" / "briefs" / "t1.md"
    brief.parent.mkdir(parents=True)
    brief.write_text("SECRET-BRIEF-BODY")
    task = TaskSpec(id="t1", text="do it", brief_path=brief)
    prompt = common.build_prompt(task)
    assert ".agentstack/briefs/t1.md" in prompt
    assert "SECRET-BRIEF-BODY" not in prompt
