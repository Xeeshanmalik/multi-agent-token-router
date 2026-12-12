"""Ranking, ranges, budgets and determinism."""

from pathlib import Path

import pytest
from test_m4_select_support import (
    NO_RG,
    FakeMapper,
    WordCounter,
    make_snapshot,
    paths,
    select,
)

from agentstack.context.select import ContextSelector, render_reference
from agentstack.context.select_terms import extract_terms, mentioned_paths
from agentstack.contracts import ContextSelectionService, TaskSpec


def numbered(count: int, **marks: str) -> str:
    """`count` lines, with `marks` like l10="text" replacing individual lines."""
    return "".join(f"{marks.get(f'l{i}', f'value = {i}')}\n" for i in range(1, count + 1))


def test_satisfies_the_selection_port() -> None:
    assert isinstance(ContextSelector(FakeMapper(), WordCounter()), ContextSelectionService)


def test_terms_are_literal_distinct_and_split_from_identifiers() -> None:
    terms = extract_terms("Fix the parseConfig bug in load_settings, parseConfig!")
    assert terms[:2] == ["parseconfig", "bug"]
    assert {"load_settings", "parse", "config", "load", "settings"} <= set(terms)
    assert "the" not in terms
    assert len(terms) == len(set(terms))


def test_hints_come_first_and_terms_are_bounded() -> None:
    terms = extract_terms(" ".join(f"word{i}" for i in range(100)), ["tokenizer"])
    assert terms[0] == "tokenizer"
    assert len(terms) == 24


def test_paths_named_in_the_task_are_recognized() -> None:
    assert mentioned_paths(["update ./src/app/Main.py and README.md"]) == [
        "src/app/main.py",
        "readme.md",
    ]


def test_content_matches_select_a_small_window(tmp_path: Path) -> None:
    snapshot = make_snapshot(tmp_path / "r", {"a.py": numbered(30, l10="retry_limit = 5")})
    pack = select(snapshot, "raise the retry_limit")
    assert [(r.path, r.lines.start, r.lines.end) for r in pack.references] == [("a.py", 7, 13)]
    assert "retry_limit" in pack.references[0].reason


def test_a_matching_symbol_selects_its_whole_range(tmp_path: Path) -> None:
    snapshot = make_snapshot(
        tmp_path / "r",
        {"a.py": numbered(40, l20="def parse_config():")},
        symbols={"a.py": [("parse_config", 20, 28)]},
    )
    pack = select(snapshot, "parse_config crashes")
    assert (pack.references[0].lines.start, pack.references[0].lines.end) == (20, 28)
    assert "symbol parse_config" in pack.references[0].reason


def test_a_symbol_match_outranks_a_passing_mention(tmp_path: Path) -> None:
    snapshot = make_snapshot(
        tmp_path / "r",
        {"a_mention.py": "# see scheduler\n", "z_impl.py": "def scheduler():\n    pass\n"},
        symbols={"z_impl.py": [("scheduler", 1, 2)]},
    )
    assert paths(select(snapshot, "the scheduler is slow")) == ["z_impl.py", "a_mention.py"]


def test_a_path_named_in_the_task_ranks_first(tmp_path: Path) -> None:
    snapshot = make_snapshot(
        tmp_path / "r", {"a.py": "timeout\ntimeout\ntimeout\n", "net/z.py": "x = 1\n"}
    )
    assert paths(select(snapshot, "fix the timeout in net/z.py"))[0] == "net/z.py"


def test_classifier_hints_change_the_ranking(tmp_path: Path) -> None:
    snapshot = make_snapshot(tmp_path / "r", {"billing.py": "x = 1\n", "other.py": "y = 2\n"})
    assert paths(select(snapshot, "make it faster")) == []
    assert paths(select(snapshot, "make it faster", hints=["billing"])) == ["billing.py"]


def test_the_map_purpose_line_can_select_a_file(tmp_path: Path) -> None:
    snapshot = make_snapshot(
        tmp_path / "r", {"q.py": "x = 1\n"}, purposes={"q.py": "invoice export helpers"}
    )
    assert paths(select(snapshot, "invoice totals are wrong")) == ["q.py"]


def test_ties_are_broken_by_path(tmp_path: Path) -> None:
    snapshot = make_snapshot(tmp_path / "r", {n: "needle\n" for n in ("c.py", "a.py", "b.py")})
    assert paths(select(snapshot, "needle")) == ["a.py", "b.py", "c.py"]


def test_selection_is_deterministic(tmp_path: Path) -> None:
    files = {f"m{i}.py": numbered(20, l5="needle here", l15="haystack") for i in range(12)}
    snapshot = make_snapshot(tmp_path / "r", files)
    assert select(snapshot, "needle haystack") == select(snapshot, "needle haystack")


def test_nearby_matches_merge_into_one_range(tmp_path: Path) -> None:
    snapshot = make_snapshot(tmp_path / "r", {"a.py": numbered(40, l10="needle", l14="needle")})
    ranges = [(r.lines.start, r.lines.end) for r in select(snapshot, "needle").references]
    assert ranges == [(7, 17)]


def test_distant_matches_stay_separate_and_in_line_order(tmp_path: Path) -> None:
    snapshot = make_snapshot(tmp_path / "r", {"a.py": numbered(100, l80="needle", l10="needle")})
    ranges = [(r.lines.start, r.lines.end) for r in select(snapshot, "needle").references]
    assert ranges == [(7, 13), (77, 83)]


def test_ranges_are_clamped_to_the_file(tmp_path: Path) -> None:
    snapshot = make_snapshot(tmp_path / "r", {"a.py": "needle\nx\n"})
    reference = select(snapshot, "needle").references[0]
    assert (reference.lines.start, reference.lines.end) == (1, 2)


def test_a_huge_symbol_is_capped(tmp_path: Path) -> None:
    snapshot = make_snapshot(
        tmp_path / "r", {"a.py": numbered(900)}, symbols={"a.py": [("giant", 1, 900)]}
    )
    reference = select(snapshot, "giant").references[0]
    assert reference.lines.end - reference.lines.start + 1 == 200


def test_at_most_five_ranges_per_file(tmp_path: Path) -> None:
    marks = {f"l{n}": "needle" for n in range(10, 400, 30)}
    snapshot = make_snapshot(tmp_path / "r", {"a.py": numbered(420, **marks)})
    assert len(select(snapshot, "needle").references) == 5


def test_the_reference_metadata_stays_within_the_token_budget(tmp_path: Path) -> None:
    snapshot = make_snapshot(tmp_path / "r", {f"f{i:02}.py": "needle\n" for i in range(40)})
    pack = select(snapshot, "needle", max_tokens=20)
    rendered = "\n".join(render_reference(r) for r in pack.references)
    assert 0 < len(rendered.split()) <= 20
    assert pack.tokens.value == len(rendered.split())
    assert pack.complete is False
    assert any("did not fit" in w for w in pack.warnings)


def test_a_zero_budget_selects_nothing(tmp_path: Path) -> None:
    snapshot = make_snapshot(tmp_path / "r", {"a.py": "needle\n"})
    pack = select(snapshot, "needle", max_tokens=0)
    assert pack.references == []
    assert pack.tokens.value == 0


def test_nothing_matching_is_a_valid_empty_selection(tmp_path: Path) -> None:
    snapshot = make_snapshot(tmp_path / "r", {"a.py": "x = 1\n"})
    pack = select(snapshot, "zebra migration")
    assert pack.references == []
    assert pack.complete is True


def test_references_carry_the_mapped_digest_and_snapshot(tmp_path: Path) -> None:
    snapshot = make_snapshot(tmp_path / "r", {"a.py": "needle\n"})
    pack = select(snapshot, "needle")
    assert pack.snapshot_id == snapshot.snapshot_id
    assert pack.references[0].content_sha256 == snapshot.files[0].content_sha256


def test_the_pack_never_contains_source_lines(tmp_path: Path) -> None:
    snapshot = make_snapshot(tmp_path / "r", {"a.py": "needle = 'SOURCE-BODY-SECRET'\n"})
    pack = select(snapshot, "needle")
    assert pack.references
    assert "SOURCE-BODY-SECRET" not in pack.model_dump_json()


def test_opaque_files_are_never_selected_and_are_reported(tmp_path: Path) -> None:
    snapshot = make_snapshot(
        tmp_path / "r", {"needle.bin": "needle\n", "a.py": "needle\n"}, opaque=["needle.bin"]
    )
    pack = select(snapshot, "needle in needle.bin")
    assert paths(pack) == ["a.py"]
    assert pack.complete is False
    assert any("uninspected" in w for w in pack.warnings)


def test_empty_files_are_not_selected(tmp_path: Path) -> None:
    snapshot = make_snapshot(tmp_path / "r", {"needle.py": ""})
    assert select(snapshot, "needle").references == []


def test_missing_ripgrep_falls_back_to_labeled_metadata_ranking(tmp_path: Path) -> None:
    snapshot = make_snapshot(
        tmp_path / "r",
        {"a.py": "needle\n", "needle.py": "x = 1\n"},
    )
    pack = select(snapshot, "needle", rg=NO_RG)
    assert paths(pack) == ["needle.py"]
    assert pack.complete is False
    assert any("ripgrep is unavailable" in w and "metadata only" in w for w in pack.warnings)
    assert pack == select(snapshot, "needle", rg=NO_RG)


def test_no_searchable_terms_is_labeled(tmp_path: Path) -> None:
    snapshot = make_snapshot(tmp_path / "r", {"a.py": "x = 1\n"})
    pack = select(snapshot, "fix it !!")
    assert pack.references == []
    assert any("no searchable terms" in w for w in pack.warnings)


def test_a_task_id_the_pack_cannot_hold_is_rejected(tmp_path: Path) -> None:
    snapshot = make_snapshot(tmp_path / "r", {"a.py": "x\n"})
    selector = ContextSelector(FakeMapper(), WordCounter())
    with pytest.raises(ValueError, match="task id"):
        selector.select(TaskSpec(id="x" * 65, text="needle"), snapshot, deadline=None)
