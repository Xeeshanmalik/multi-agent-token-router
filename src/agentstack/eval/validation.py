"""Strict bounded parsing for manifests with no executable or telemetry authority."""

from collections.abc import Hashable
from hashlib import sha256
from typing import cast

import yaml
from pydantic import ValidationError
from yaml.events import (
    AliasEvent,
    CollectionEndEvent,
    CollectionStartEvent,
    ScalarEvent,
)
from yaml.nodes import MappingNode

from agentstack.contracts import GoldenCase, GoldenSet

MAX_MANIFEST_BYTES = 512 * 1024


class _ManifestLoader(yaml.SafeLoader):
    def construct_mapping(self, node: MappingNode, deep: bool = False) -> dict[Hashable, object]:
        result: dict[Hashable, object] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if type(key) is not str or key in result:
                raise ValueError("golden mapping keys must be unique strings")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def parse_manifest(raw: bytes) -> GoldenSet:
    """Parse an entire bounded YAML document, rejecting aliases and explicit tags."""
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ValueError("golden manifest exceeds byte budget")
    try:
        text = raw.decode("utf-8")
        if "\0" in text:
            raise ValueError("golden manifest contains NUL")
        depth = 0
        for count, event in enumerate(yaml.parse(text, Loader=yaml.SafeLoader), start=1):
            if count > 5000 or isinstance(event, AliasEvent):
                raise ValueError("golden aliases or excessive nodes")
            if isinstance(event, (CollectionStartEvent, ScalarEvent)) and (
                event.tag is not None or event.anchor is not None
            ):
                raise ValueError("golden tags and anchors are forbidden")
            if isinstance(event, CollectionStartEvent):
                depth += 1
                if depth > 4:
                    raise ValueError("golden nesting exceeds budget")
            elif isinstance(event, CollectionEndEvent):
                depth -= 1
        document: object = yaml.load(text, Loader=_ManifestLoader)  # noqa: S506
        if not isinstance(document, dict) or set(document) != {"version", "cases"}:
            raise ValueError("golden requires only version and cases")
        if type(document["version"]) is not int or document["version"] != 1:
            raise ValueError("unsupported golden version")
        items = document["cases"]
        if not isinstance(items, list) or not 1 <= len(items) <= 100:
            raise ValueError("golden requires 1..100 cases")
        cases = tuple(GoldenCase.model_validate(item, strict=True) for item in items)
        return GoldenSet(cases=cases, manifest_digest=sha256(raw).hexdigest())
    except (UnicodeError, yaml.YAMLError, ValueError, TypeError, RecursionError):
        raise ValueError("invalid golden manifest") from None


def validate_suite(suite: GoldenSet) -> GoldenSet:
    """Revalidate even constructed records before invoking approvals or executors."""
    try:
        return GoldenSet.model_validate(cast("object", suite.model_dump()), strict=True)
    except (ValidationError, AttributeError, TypeError, ValueError):
        raise ValueError("invalid golden suite") from None
