"""Real B1 maps feed B3 selection in isolated repositories, without model calls."""

import os
import subprocess
import time
from pathlib import Path

import pytest

from agentstack.context.select import ContextSelector
from agentstack.contracts import (
    LocalTextResult,
    StaleContextError,
    TaskSpec,
    TokenEstimate,
    TokenUsage,
)


class Counter:
    """Explicit word estimate, unrelated to measured provider usage."""

    def count(self, text: str) -> TokenEstimate:
        return TokenEstimate(value=len(text.split()), method="estimate", identity="test-words/1")


class Local:
    """Synthetic local text service; never starts or contacts a model."""

    identity = "fake-local/1"

    def summarize(self, text: str, *, max_tokens: int, deadline: float | None) -> LocalTextResult:
        return LocalTextResult(
            text="Module operations.",
            usage=TokenUsage(input_tokens=8, output_tokens=2, method="reported"),
        )


def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Initialize a tiny repository without user/system Git configuration."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    root = tmp_path / "repo"
    root.mkdir()
    (root / "worker.py").write_text("def retry_worker():\n    return 1\n", encoding="utf-8")
    (root / "other.ts").write_text("export function renderPage() { return 2; }\n", encoding="utf-8")
    for args in (("init", "-q"), ("add", "."), ("commit", "-qm", "initial")):
        subprocess.run(  # noqa: S603 - fixed argv in an isolated test repository
            [  # noqa: S607 - tested installed dependency
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
                "-c",
                "core.hooksPath=/dev/null",
                *args,
            ],
            cwd=root,
            check=True,
            capture_output=True,
        )
    return root


def test_real_map_symbols_select_digest_bound_ranges_without_cache_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentstack.context.repomap import RepositoryMapBuilder

    root = repository(tmp_path, monkeypatch)
    counter = Counter()
    mapper = RepositoryMapBuilder(Local(), counter)
    deadline = time.monotonic() + 15
    snapshot = mapper.build(root, persist=False, deadline=deadline)
    pack = ContextSelector(mapper, counter).select(
        TaskSpec(id="selected", text="Improve retry_worker"), snapshot, deadline=deadline
    )
    assert pack.complete
    assert [r.path for r in pack.references] == ["worker.py"]
    assert (pack.references[0].lines.start, pack.references[0].lines.end) == (1, 2)
    assert pack.references[0].content_sha256 == snapshot.files[-1].content_sha256
    assert "return 1" not in pack.model_dump_json()
    assert not (root / ".agentstack").exists()


@pytest.mark.parametrize("change", ["same_size", "untracked", "deleted", "renamed"])
def test_real_map_inventory_or_content_changes_refuse_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from agentstack.context.repomap import RepositoryMapBuilder

    root = repository(tmp_path, monkeypatch)
    counter = Counter()
    mapper = RepositoryMapBuilder(Local(), counter)
    deadline = time.monotonic() + 15
    snapshot = mapper.build(root, persist=False, deadline=deadline)
    target = root / "worker.py"
    if change == "same_size":
        before = target.stat()
        target.write_text("def retry_worker():\n    return 2\n", encoding="utf-8")
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    elif change == "untracked":
        (root / "extra.py").write_text("new = True\n", encoding="utf-8")
    elif change == "deleted":
        target.unlink()
    else:
        target.rename(root / "renamed.py")
    with pytest.raises(StaleContextError):
        ContextSelector(mapper, counter).select(
            TaskSpec(id="selected", text="Improve retry_worker"), snapshot, deadline=deadline
        )
