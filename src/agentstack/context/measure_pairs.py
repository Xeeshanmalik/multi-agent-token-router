"""Judge one sample's observations: the frozen status precedence and exact totals."""

from collections.abc import Sequence

from agentstack.contracts import ContextMeasurement, TokenComparisonPair

_UNRESOLVED = frozenset({"", "unknown", "default", "same", "latest", "auto"})
_HASHES = ("repo_hash", "base_commit", "task_hash", "configuration_hash")


def total_tokens(record: ContextMeasurement) -> int | None:
    """Reported provider input+output plus compression overhead, or None if any part is unknown.

    Provider usage must be reported. Compression usage must be reported too, or be an explicit
    `no_calls` zero. Estimates, tokenizer counts and missing counts are never measured usage.
    """
    provider, packing = record.provider_usage, record.packing_usage
    if provider.method != "reported" or packing.method not in ("reported", "no_calls"):
        return None
    counts = (
        provider.input_tokens,
        provider.output_tokens,
        packing.input_tokens,
        packing.output_tokens,
    )
    known = [c for c in counts if c is not None]
    return sum(known) if len(known) == len(counts) else None


def _resolved(value: str | None) -> bool:
    return value is not None and value.strip().lower() not in _UNRESOLVED


def provenance_problem(baseline: ContextMeasurement, brief: ContextMeasurement) -> str | None:
    """Why the two runs are not the same experiment, or None if they are."""
    differing = [name for name in _HASHES if getattr(baseline, name) != getattr(brief, name)]
    if differing:
        return f"differs in {', '.join(differing)}"
    for record in (baseline, brief):
        if not all(_resolved(e.model_id) and _resolved(e.cli_version) for e in record.execution):
            return f"{record.mode} has an unresolved model or CLI version"
    if baseline.execution != brief.execution:
        return "the actual execution sequence differs"
    return None


def _modes(records: Sequence[ContextMeasurement]) -> str:
    return " and ".join(r.mode for r in records)


def compare_sample(sample_id: str, records: Sequence[ContextMeasurement]) -> TokenComparisonPair:
    """Turn every observation of one sample into exactly one row.

    Precedence: duplicate mode, missing mode, failed or incomplete outcome, provenance
    mismatch, unknown usage, comparable. A duplicated sample shows neither record, so no
    observation is preferred over another.
    """
    baselines = [r for r in records if r.mode == "baseline"]
    briefs = [r for r in records if r.mode == "brief"]
    if len(baselines) > 1 or len(briefs) > 1:
        return TokenComparisonPair(
            sample_id=sample_id,
            status="duplicate",
            note=f"{len(baselines)} baseline and {len(briefs)} brief observations; none preferred",
        )
    baseline = baselines[0] if baselines else None
    brief = briefs[0] if briefs else None
    if baseline is None or brief is None:
        return TokenComparisonPair(
            sample_id=sample_id,
            baseline=baseline,
            brief=brief,
            status="missing_baseline" if baseline is None else "missing_brief",
        )
    failed = [r for r in (baseline, brief) if not (r.completed and r.passed)]
    if failed:
        return TokenComparisonPair(
            sample_id=sample_id,
            baseline=baseline,
            brief=brief,
            status="failed",
            note=f"{_modes(failed)} did not complete and pass",
        )
    problem = provenance_problem(baseline, brief)
    if problem is not None:
        return TokenComparisonPair(
            sample_id=sample_id,
            baseline=baseline,
            brief=brief,
            status="provenance_mismatch",
            note=problem,
        )
    before, after = total_tokens(baseline), total_tokens(brief)
    if before is None or after is None:
        unknown = [r for r in (baseline, brief) if total_tokens(r) is None]
        return TokenComparisonPair(
            sample_id=sample_id,
            baseline=baseline,
            brief=brief,
            status="unknown_usage",
            note=f"{_modes(unknown)} lacks fully reported usage",
        )
    return TokenComparisonPair(
        sample_id=sample_id,
        baseline=baseline,
        brief=brief,
        status="comparable",
        baseline_tokens=before,
        brief_tokens=after,
        saved_tokens=before - after,
    )
