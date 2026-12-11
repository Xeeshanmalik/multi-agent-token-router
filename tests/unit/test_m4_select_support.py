"""A typed fake map service and counter for selector unit tests (no test cases here)."""

import hashlib
from collections.abc import Mapping, Sequence
from pathlib import Path

from agentstack.context.select import ContextSelector
from agentstack.contracts import (
    ContextPack,
    LineRange,
    MapFile,
    MapSymbol,
    RepositoryMap,
    TaskSpec,
    TokenEstimate,
)

NO_RG = "agentstack-no-such-ripgrep"


class WordCounter:
    """Counts whitespace-separated words."""

    def count(self, text: str) -> TokenEstimate:
        return TokenEstimate(value=len(text.split()), method="estimate", identity="words")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class FakeMapper:
    """Validates by comparing the whole inventory and every digest, like a real map service."""

    def __init__(self) -> None:
        self.validations = 0
        self.answers: list[bool | Exception] = []

    def build(self, repo: Path, *, deadline: float | None, persist: bool) -> RepositoryMap:
        raise AssertionError("the selector must not build maps")

    def validate(self, snapshot: RepositoryMap, *, deadline: float | None) -> bool:
        self.validations += 1
        if self.answers:
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        root = snapshot.repo_root
        on_disk = {
            p.relative_to(root).as_posix()
            for p in root.rglob("*")
            if p.is_file() and ".agentstack" not in p.parts
        }
        mapped = {f.path for f in snapshot.files if not f.path.startswith(".agentstack/")}
        return on_disk == mapped and all(
            f.content_sha256 is None or digest(root / f.path) == f.content_sha256
            for f in snapshot.files
        )


def make_snapshot(
    root: Path,
    files: Mapping[str, str],
    *,
    symbols: Mapping[str, Sequence[tuple[str, int, int]]] | None = None,
    purposes: Mapping[str, str] | None = None,
    opaque: Sequence[str] = (),
    complete: bool | None = None,
) -> RepositoryMap:
    """Write `files` under `root` and describe them as a map snapshot."""
    root.mkdir(parents=True, exist_ok=True)
    entries = []
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        if name in opaque:
            entries.append(
                MapFile(path=name, language="binary", parser="uninspected", skipped_reason="binary")
            )
            continue
        entries.append(
            MapFile(
                path=name,
                language="python",
                content_sha256=digest(path),
                line_count=len(body.splitlines()),
                parser="python_ast",
                symbols=[
                    MapSymbol(name=n, kind="function", lines=LineRange(start=a, end=b))
                    for n, a, b in (symbols or {}).get(name, [])
                ],
                purpose=(purposes or {}).get(name, ""),
            )
        )
    return RepositoryMap(
        repo_root=root.resolve(),
        base_commit="a" * 40,
        snapshot_id="b" * 64,
        parser_identity="fake-parser",
        summarizer_identity="none",
        files=entries,
        complete=not opaque if complete is None else complete,
    )


def select(
    snapshot: RepositoryMap,
    text: str,
    *,
    mapper: FakeMapper | None = None,
    rg: str = "rg",
    hints: Sequence[str] = (),
    max_tokens: int = 1200,
    deadline: float | None = None,
) -> ContextPack:
    selector = ContextSelector(mapper or FakeMapper(), WordCounter(), rg_binary=rg)
    return selector.select(
        TaskSpec(id="t1", text=text),
        snapshot,
        hints=hints,
        max_tokens=max_tokens,
        deadline=deadline,
    )


def paths(pack: ContextPack) -> list[str]:
    return list(dict.fromkeys(r.path for r in pack.references))
