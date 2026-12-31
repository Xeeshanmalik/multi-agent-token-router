"""Bounded golden manifest loading without repository or runtime side effects."""

from pathlib import Path

from agentstack.contracts import GoldenSet
from agentstack.eval.validation import MAX_MANIFEST_BYTES, parse_manifest


def load_golden(path: Path) -> GoldenSet:
    """Load at most 512 KiB of local YAML and hash its exact bytes."""
    with path.open("rb") as stream:
        raw = stream.read(MAX_MANIFEST_BYTES + 1)
    return parse_manifest(raw)
