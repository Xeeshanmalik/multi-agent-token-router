"""On-disk schema of `.agentstack/cache/repomap-<head>.json` (B1).

Records hold structural metadata only (digest, symbols, one-line purpose, identities): never
source bodies. The checksum covers the canonical JSON of every other field.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from agentstack.context.map_identity import canonical_json, sha256_hex
from agentstack.contracts import MapSymbol

CACHE_VERSION = 1


class CachedFile(BaseModel):
    """Reusable per-file result, valid only for the same content digest and identities."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    language: str
    parser: Literal["python_ast", "tree_sitter", "lexical"]
    parser_identity: str
    line_count: int = Field(ge=0)
    symbols: list[MapSymbol]
    parse_warning: str | None
    purpose: str = Field(max_length=300)
    purpose_identity: str


class CacheDocument(BaseModel):
    """The cache file: version, HEAD, records and a checksum over the rest."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[1]
    head: str
    files: list[CachedFile]
    checksum: str


def checksum(version: int, head: str, files: list[CachedFile]) -> str:
    """SHA-256 over the canonical JSON of the version, HEAD and records."""
    payload = {
        "version": version,
        "head": head,
        "files": [f.model_dump(mode="json") for f in files],
    }
    return sha256_hex(canonical_json(payload))
