"""Hostile golden manifests are rejected before any orchestration can start."""

from hashlib import sha256
from pathlib import Path

import pytest
import yaml

from agentstack.contracts import GoldenSet
from agentstack.eval.golden import load_golden
from agentstack.eval.validation import MAX_MANIFEST_BYTES, parse_manifest, validate_suite

REF = "a" * 40


def _case(**changes: object) -> dict[str, object]:
    return {
        "id": "case-1",
        "task": "Fix a small bug.",
        "repo_ref": REF,
        "verify": "python -m pytest -q",
        "cheapest_tier": 1,
        "readonly": False,
        **changes,
    }


def _raw(cases: object | None = None, **changes: object) -> bytes:
    return yaml.safe_dump(
        {"version": 1, "cases": [_case()] if cases is None else cases, **changes}
    ).encode()


def test_loader_hashes_exact_file_bytes_and_returns_tuple(tmp_path: Path) -> None:
    raw = b"# deliberately retain a comment\n" + _raw()
    path = tmp_path / "golden.yaml"
    path.write_bytes(raw)
    suite = load_golden(path)
    assert suite.manifest_digest == sha256(raw).hexdigest()
    assert isinstance(suite.cases, tuple)
    assert suite.cases[0].repo_ref == REF


def test_loader_different_whitespace_changes_digest() -> None:
    assert parse_manifest(_raw()).manifest_digest != parse_manifest(_raw() + b"\n").manifest_digest


def test_loader_reads_only_bounded_prefix(tmp_path: Path) -> None:
    path = tmp_path / "large.yaml"
    path.write_bytes(b"#" * (MAX_MANIFEST_BYTES + 1))
    with pytest.raises(ValueError, match="byte budget"):
        load_golden(path)


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"null",
        b"[]",
        b"version: 1\ncases: []",
        b"version: 1\ncases: {}",
        b"version: 1\ncases: [null]",
        b"version: 1\ncases: []\nversion: 1",
        b"version: 1\ncases: &cases []\nother: *cases",
        b"version: 1\ncases: &cases []",
        b"version: !!int 1\ncases: []",
        b"!!python/object/apply:os.system ['echo unsafe']",
        b"version: 1\ncases: !custom []",
        b"version: 1\ncases: []\n---\nversion: 1",
        b"version: 1\ncases: [[[[[[[]]]]]]]",
        b"version: 1\ncases: [\n",
        b"version: 1\ncases: []\0",
        b"\xff",
        b"{[a, b]: value}",
        b"version: 1\ncases: []\n<<: {}",
    ],
)
def test_loader_rejects_hostile_yaml(raw: bytes) -> None:
    with pytest.raises(ValueError, match="invalid golden"):
        parse_manifest(raw)


@pytest.mark.parametrize("version", [True, False, 1.0, "1", 0, 2, None])
def test_loader_requires_strict_version(version: object) -> None:
    with pytest.raises(ValueError, match="invalid golden"):
        parse_manifest(_raw(version=version))


@pytest.mark.parametrize("key", ["manifest_digest", "evidence", "models", "budget", "repo"])
def test_loader_rejects_top_level_authority(key: str) -> None:
    with pytest.raises(ValueError, match="invalid golden"):
        parse_manifest(_raw(**{key: "untrusted"}))


@pytest.mark.parametrize(
    "changes",
    [
        {"id": "../escape"},
        {"id": "a/b"},
        {"id": "a.b"},
        {"id": "a\\b"},
        {"id": "a b"},
        {"id": "é"},
        {"id": "a" * 81},
        {"id": ""},
        {"id": 1},
        {"repo_ref": "main"},
        {"repo_ref": "https://example.invalid/repo"},
        {"repo_ref": "$(malicious)"},
        {"repo_ref": "a" * 39},
        {"repo_ref": "A" * 40},
        {"task": ""},
        {"task": "  "},
        {"task": "x" * 16385},
        {"task": "é" * 8193},
        {"task": "secret\0task"},
        {"task": ["nested"]},
        {"task": False},
        {"verify": ""},
        {"verify": "x" * 4097},
        {"verify": "é" * 2049},
        {"verify": "secret\0verify"},
        {"readonly": "false"},
        {"readonly": 0},
        {"cheapest_tier": True},
        {"cheapest_tier": 1.0},
        {"cheapest_tier": -1},
        {"cheapest_tier": 4},
        {"agent": "claude"},
        {"cost": 0},
        {"consent": True},
        {"model": "untrusted"},
        {"evidence": "live"},
    ],
)
def test_loader_rejects_invalid_case_fields(changes: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="invalid golden"):
        parse_manifest(_raw([_case(**changes)]))


def test_loader_rejects_duplicate_nested_keys() -> None:
    raw = _raw().replace(b"  task:", b"  readonly: false\n  task:")
    with pytest.raises(ValueError, match="invalid golden"):
        parse_manifest(raw)


def test_loader_rejects_duplicate_case_ids() -> None:
    with pytest.raises(ValueError, match="invalid golden"):
        parse_manifest(_raw([_case(), _case()]))


def test_loader_rejects_101_cases() -> None:
    with pytest.raises(ValueError, match="invalid golden"):
        parse_manifest(_raw([_case(id=f"case-{index}") for index in range(101)]))


def test_loader_accepts_100_cases_and_full_sha256_refs() -> None:
    suite = parse_manifest(
        _raw([_case(id=f"case-{index}", repo_ref="b" * 64) for index in range(100)])
    )
    assert len(suite.cases) == 100


def test_loader_accepts_exact_byte_budgets() -> None:
    suite = parse_manifest(_raw([_case(task="é" * 8192, verify="é" * 2048)]))
    assert len(suite.cases[0].task.encode()) == 16384


def test_loader_rejects_excessive_yaml_nodes() -> None:
    with pytest.raises(ValueError, match="invalid golden"):
        parse_manifest(b"version: 1\ncases: [" + b"1," * 5000 + b"]")


def test_validation_rejects_constructed_invalid_suite() -> None:
    invalid = GoldenSet.model_construct(cases=(), manifest_digest="a" * 64)
    with pytest.raises(ValueError, match="invalid golden suite"):
        validate_suite(invalid)


def test_loader_errors_do_not_echo_secret_input() -> None:
    with pytest.raises(ValueError, match=r"^invalid golden manifest$"):
        parse_manifest(_raw([_case(task={"credential": "SECRET"})]))
