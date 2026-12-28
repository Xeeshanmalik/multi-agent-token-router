"""Real guarded M5 facade over fake adapters, temporary repos and actual stores."""

from collections.abc import Callable
from pathlib import Path
from typing import Literal

from test_m3_director_support import git, init_repo

from agentstack.adapters.fake import FakeAdapter, FakeOutcome
from agentstack.config import Config
from agentstack.contracts import Adapter, AgentName, SurfaceEvent, SurfaceRequest, TaskRecord
from agentstack.director import runtime
from agentstack.surfaces.service import RuntimeSurfaceService


def service(
    root: Path,
    db: Path,
    adapters: dict[tuple[AgentName, int], Adapter],
    *,
    channel: Literal["terminal", "mcp"] = "terminal",
) -> RuntimeSurfaceService:
    """Inject only fake adapters while retaining real privacy/budget/verify/workspace wiring."""

    def factory(
        repo: Path,
        config: Config,
        approve: runtime.Approval,
        progress: Callable[[TaskRecord], None],
    ) -> runtime.Runtime:
        return runtime.build_runtime(
            repo, config, approve, progress=progress, adapters=adapters, db_path=db
        )

    return RuntimeSurfaceService(root, channel=channel, runtime_factory=factory)


def configured_repo(path: Path) -> Path:
    """A project whose explicit verification configuration is part of its starting source."""
    root = init_repo(path)
    (root / "agentstack.yaml").write_text('verify: "test -f result.txt"\n')
    git(root, "add", "agentstack.yaml")
    git(root, "commit", "-qm", "config")
    return root


def test_route_has_no_durable_state_and_no_dispatch(tmp_path: Path) -> None:
    repo = configured_repo(tmp_path / "repo")
    adapter = FakeAdapter(runs_dir=tmp_path / "runs")
    facade = service(repo, tmp_path / "db", {("local", 1): adapter})
    response = facade.call(
        SurfaceRequest(action="route", task="fix README.md", agent="local"),
        approve=lambda request: False,
        progress=lambda event: None,
    )
    assert response.ok is True
    assert response.decision is not None
    assert adapter.calls == []
    assert not (repo / ".agentstack").exists()
    assert not (tmp_path / "db").exists()


def test_declined_write_consent_dispatches_nothing(tmp_path: Path) -> None:
    repo = configured_repo(tmp_path / "repo")
    adapter = FakeAdapter(runs_dir=tmp_path / "runs")
    facade = service(repo, tmp_path / "db", {("local", 1): adapter})
    response = facade.call(
        SurfaceRequest(action="delegate", task="fix README.md", agent="local"),
        approve=lambda request: False,
        progress=lambda event: None,
    )
    assert response.needs_approval is True
    assert response.ok is False
    assert adapter.calls == []
    assert not (tmp_path / "db").exists()


def test_write_progress_brief_status_and_explicit_merge(tmp_path: Path) -> None:
    repo = configured_repo(tmp_path / "repo")
    adapter = FakeAdapter(
        script=[FakeOutcome(files={"result.txt": "ok"}, summary="Done")], runs_dir=tmp_path / "runs"
    )
    facade = service(repo, tmp_path / "db", {("local", 1): adapter})
    events: list[SurfaceEvent] = []
    response = facade.call(
        SurfaceRequest(action="delegate", task="fix result.txt", agent="local"),
        approve=lambda request: True,
        progress=events.append,
    )
    assert response.ok is True
    assert response.task is not None
    assert {"routing", "routed", "running", "completed"} <= {e.phase for e in events}
    identifier = response.task.task_id
    brief = facade.call(
        SurfaceRequest(action="brief", task_id=identifier),
        approve=lambda request: False,
        progress=events.append,
    )
    assert brief.ok is True
    assert brief.brief is not None
    assert "## Relevant files" in brief.brief.text
    assert not (repo / "result.txt").exists()
    rejected = facade.call(
        SurfaceRequest(action="merge", task_id=identifier),
        approve=lambda request: False,
        progress=events.append,
    )
    assert rejected.needs_approval is True
    merged = facade.call(
        SurfaceRequest(action="merge", task_id=identifier),
        approve=lambda request: True,
        progress=events.append,
    )
    assert merged.ok is True
    assert (repo / "result.txt").read_text() == "ok"
    assert git(repo, "ls-files", "--", ".agentstack") == ""


def test_mcp_egress_withholds_private_brief_summary_and_paths(tmp_path: Path) -> None:
    repo = configured_repo(tmp_path / "repo")
    secret = repo / "secrets/key.env"
    secret.parent.mkdir()
    secret.write_text("PRIVATE_FORECAST_BODY")
    git(repo, "add", "secrets/key.env")
    git(repo, "commit", "-qm", "private")
    adapter = FakeAdapter(
        script=[FakeOutcome(summary="PRIVATE_FORECAST_BODY")], runs_dir=tmp_path / "runs"
    )
    facade = service(repo, tmp_path / "db", {("local", 1): adapter}, channel="mcp")
    response = facade.call(
        SurfaceRequest(
            action="delegate", task="review secrets/key.env", agent="local", readonly=True
        ),
        approve=lambda request: False,
        progress=lambda event: None,
    )
    assert response.ok is True
    assert response.task is not None
    assert "PRIVATE_FORECAST_BODY" not in response.model_dump_json()
    brief = facade.call(
        SurfaceRequest(action="brief", task_id=response.task.task_id),
        approve=lambda request: False,
        progress=lambda event: None,
    )
    assert brief.ok is False
    assert brief.brief is None
    status = facade.call(
        SurfaceRequest(action="status"), approve=lambda request: False, progress=lambda event: None
    )
    assert "PRIVATE_FORECAST_BODY" not in status.model_dump_json()


def test_request_model_copy_cannot_grant_execution_authority(tmp_path: Path) -> None:
    facade = RuntimeSurfaceService(tmp_path)
    request = SurfaceRequest(action="delegate", task="work").model_copy(update={"approved": True})
    response = facade.call(request, approve=lambda request: True, progress=lambda event: None)
    assert response.ok is False
    assert not (tmp_path / ".agentstack").exists()
