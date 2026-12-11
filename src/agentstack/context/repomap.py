"""B1 repository map service: inventory, symbols, local purposes and incremental cache (§5.8).

`RepositoryMapBuilder` implements `RepositoryMapService`. Every build re-reads and re-hashes
every file within the limits; cached symbols are reused only for the same path, content digest
and parser identity, and cached purposes only for the same summarizer identity. HEAD, mtime and
size are never treated as proof of unchanged content. `persist=False` writes nothing.
"""

from dataclasses import dataclass, field
from pathlib import Path

from agentstack.context.cache import load_cache, write_cache
from agentstack.context.cache_schema import CachedFile
from agentstack.context.map_errors import RepositoryMapError
from agentstack.context.map_identity import sha256_hex, snapshot_id
from agentstack.context.map_inventory import (
    FileRead,
    expired,
    head_commit,
    is_binary,
    list_paths,
    read_file,
    resolve_root,
)
from agentstack.context.map_purpose import (
    FALLBACK_IDENTITY,
    PurposeWriter,
    combined_usage,
    summarizer_identity,
)
from agentstack.context.symbols import ParsedFile, language_of, parse_file, parser_identity
from agentstack.contracts import (
    ContextLimits,
    LocalTextService,
    MapFile,
    RepositoryMap,
    TokenCounter,
)
from agentstack.director.routing_secrets import redact

DEADLINE_REASON = "deadline reached"
TOTAL_BYTES_REASON = "total byte limit reached"
DEFAULT_LIMITS = ContextLimits()  # frozen record, so one shared default instance is safe


@dataclass
class _Scan:
    """Bounded read stage shared by build and validate."""

    root: Path
    limits: ContextLimits
    deadline: float | None
    total: int = 0
    omitted: int = 0
    stopped: str | None = None
    warnings: list[str] = field(default_factory=list)

    def paths(self) -> list[str]:
        paths, warnings = list_paths(self.root, self.deadline)
        self.warnings += warnings
        if len(paths) > self.limits.max_files:
            self.omitted = len(paths) - self.limits.max_files
            self.warnings.append(f"{self.omitted} files omitted: file count limit reached")
            paths = paths[: self.limits.max_files]
        return paths

    def read(self, path: str) -> FileRead | None:
        if self.stopped is None and expired(self.deadline):
            self.stopped = DEADLINE_REASON
        if self.stopped is not None:
            return FileRead(path, None, self.stopped)
        result = read_file(self.root, path, self.limits.max_file_bytes)
        if result is None or result.data is None:
            return result
        if self.total + len(result.data) > self.limits.max_total_bytes:
            self.stopped = TOTAL_BYTES_REASON
            return FileRead(path, None, self.stopped)
        self.total += len(result.data)
        return result


class RepositoryMapBuilder:
    """Concrete `RepositoryMapService`; the constructor only stores its collaborators."""

    def __init__(
        self,
        local: LocalTextService | None,
        counter: TokenCounter,
        *,
        limits: ContextLimits = DEFAULT_LIMITS,
    ) -> None:
        self._local = local
        self._counter = counter
        self._limits = limits

    def build(self, repo: Path, *, deadline: float | None, persist: bool) -> RepositoryMap:
        """Build a bounded map; persist=False creates no cache/state/artifacts.

        Raises RepositoryMapError for an unsafe root, an unborn HEAD, a Git failure, or a
        deadline that expires before the inventory is known.
        """
        if expired(deadline):
            raise RepositoryMapError("deadline reached before mapping started")
        root = resolve_root(repo, deadline)
        head = head_commit(root, deadline)
        scan = _Scan(root, self._limits, deadline)
        paths = scan.paths()
        counter_id = self._counter.count("").identity
        max_tokens = self._limits.purpose_tokens
        service = self._local.identity if self._local is not None else FALLBACK_IDENTITY
        summarizer = summarizer_identity(service, max_tokens, counter_id)
        fallback = summarizer_identity(FALLBACK_IDENTITY, max_tokens, counter_id)
        parsers = parser_identity()
        cached, cache_warning = load_cache(root, head)
        warnings = [*scan.warnings, *([cache_warning] if cache_warning else [])]
        writer = PurposeWriter(
            self._local, self._counter, max_tokens, deadline, summarizer, fallback
        )
        files: list[MapFile] = []
        records: list[CachedFile] = []
        for path in paths:
            read = scan.read(path)
            if read is None:
                continue
            if read.data is None:
                reason = read.skipped_reason or "not inspected"
                files.append(_uninspected(path, reason))
                continue
            digest = sha256_hex(read.data)
            if is_binary(read.data):
                files.append(_uninspected(path, "binary file", digest))
                continue
            hit = cached.get(path)
            if hit is not None and (hit.content_sha256, hit.parser_identity) != (digest, parsers):
                hit = None
            parsed = _parsed(hit) if hit is not None else parse_file(path, read.data)
            if parsed.warning:
                warnings.append(f"{path}: {parsed.warning}")
            if hit is not None and hit.purpose_identity == summarizer:
                purpose_text, purpose_id = hit.purpose, hit.purpose_identity
            else:
                source = read.data.decode("utf-8", errors="replace")
                made = writer.purpose(path, parsed.language, parsed.symbols, source)
                purpose_text, purpose_id = made.text, made.identity
            files.append(_inspected(path, digest, parsed, purpose_text))
            records.append(_record(path, digest, parsed, parsers, purpose_text, purpose_id))
        fallbacks = sum(r.purpose_identity == fallback for r in records)
        if fallbacks:
            cause = writer.failure or "no local text service"
            warnings.append(f"{fallbacks} purposes use the deterministic fallback ({cause})")
        if persist:
            written = write_cache(root, head, records)
            if written is not None:
                warnings.append(written)
        complete = (
            scan.stopped is None
            and not fallbacks
            and all(f.parser != "uninspected" for f in files)
            and scan.omitted == 0
        )
        return RepositoryMap(
            repo_root=root,
            base_commit=head,
            snapshot_id=snapshot_id(root, head, parsers, summarizer, self._limits, files),
            parser_identity=parsers,
            summarizer_identity=summarizer,
            files=files,
            complete=complete,
            warnings=[redact(w) for w in warnings],
            local_usage=combined_usage(writer.usages),
        )

    def validate(self, snapshot: RepositoryMap, *, deadline: float | None) -> bool:
        """Recheck actual contents/inventory, not just HEAD/mtime/size; never calls a model."""
        try:
            return self._validate(snapshot, deadline)
        except RepositoryMapError:
            return False

    def _validate(self, snapshot: RepositoryMap, deadline: float | None) -> bool:
        if expired(deadline):
            return False
        root = resolve_root(snapshot.repo_root, deadline)
        head = head_commit(root, deadline)
        if root != snapshot.repo_root or head != snapshot.base_commit:
            return False
        expected = snapshot_id(
            root,
            head,
            snapshot.parser_identity,
            snapshot.summarizer_identity,
            self._limits,
            snapshot.files,
        )
        if expected != snapshot.snapshot_id:
            return False
        recorded = {f.path: f.content_sha256 for f in snapshot.files}
        scan = _Scan(root, self._limits, deadline)
        present: set[str] = set()
        for path in scan.paths():
            if expired(deadline):
                return False
            read = read_file(root, path, self._limits.max_file_bytes)
            if read is None:
                continue
            present.add(path)
            digest = recorded.get(path)
            if digest is not None and (read.data is None or sha256_hex(read.data) != digest):
                return False
        return present == set(recorded)


def _uninspected(path: str, reason: str, digest: str | None = None) -> MapFile:
    return MapFile(
        path=path,
        language=language_of(path),
        content_sha256=digest,
        parser="uninspected",
        skipped_reason=reason,
    )


def _inspected(path: str, digest: str, parsed: ParsedFile, purpose: str) -> MapFile:
    return MapFile(
        path=path,
        language=parsed.language,
        content_sha256=digest,
        line_count=parsed.line_count,
        parser=parsed.parser,
        symbols=parsed.symbols,
        purpose=purpose,
    )


def _parsed(hit: CachedFile) -> ParsedFile:
    return ParsedFile(hit.language, hit.parser, hit.line_count, hit.symbols, hit.parse_warning)


def _record(
    path: str, digest: str, parsed: ParsedFile, parsers: str, purpose: str, purpose_id: str
) -> CachedFile:
    return CachedFile(
        path=path,
        content_sha256=digest,
        language=parsed.language,
        parser=parsed.parser,
        parser_identity=parsers,
        line_count=parsed.line_count,
        symbols=parsed.symbols,
        parse_warning=parsed.warning,
        purpose=purpose,
        purpose_identity=purpose_id,
    )
