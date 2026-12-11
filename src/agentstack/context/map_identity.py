"""Canonical hashing for map snapshots and cache checksums (B1)."""

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from agentstack.contracts import ContextLimits, MapFile

MAP_VERSION = "agentstack-repomap/1"


def canonical_json(payload: Any) -> bytes:
    """Deterministic UTF-8 JSON: sorted keys, no insignificant whitespace."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def sha256_hex(data: bytes) -> str:
    """Lowercase hexadecimal SHA-256 of `data`."""
    return hashlib.sha256(data).hexdigest()


def snapshot_id(
    root: Path,
    head: str,
    parser_identity: str,
    summarizer_identity: str,
    limits: ContextLimits,
    files: Sequence[MapFile],
) -> str:
    """Bind root, HEAD, parser/summarizer/counter identities, limits and every file record."""
    payload = {
        "version": MAP_VERSION,
        "root": str(root),
        "head": head,
        "parser": parser_identity,
        "summarizer": summarizer_identity,
        "limits": limits.model_dump(mode="json"),
        "files": [f.model_dump(mode="json") for f in files],
    }
    return sha256_hex(canonical_json(payload))
