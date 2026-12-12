"""`TokenComparator`: paired baseline/brief token totals that never invent savings.

Pure: it receives records and returns reports. It stores nothing and calls nothing.
"""

from collections import Counter, defaultdict
from collections.abc import Sequence

from agentstack.context.measure_pairs import compare_sample
from agentstack.contracts import ContextMeasurement, EvidenceKind, TokenComparisonReport

_EVIDENCE_NOTES: dict[EvidenceKind, str] = {
    "fake": "fake evidence: synthetic observations, not a live comparison",
    "unverified": "unverified evidence: not a live comparison",
}


class TokenComparator:
    """Satisfies `contracts.TokenComparisonService`."""

    def compare(self, records: Sequence[ContextMeasurement]) -> Sequence[TokenComparisonReport]:
        """One report per (experiment, evidence), one row per sample, in sorted order.

        Every record is revalidated, so a malformed one raises instead of silently vanishing.
        Aggregate totals exist only when every pair in the report is comparable.
        """
        groups: dict[tuple[str, EvidenceKind], dict[str, list[ContextMeasurement]]] = {}
        for raw in records:
            record = ContextMeasurement.model_validate(raw.model_dump(warnings=False))
            samples = groups.setdefault((record.experiment_id, record.evidence), defaultdict(list))
            samples[record.sample_id].append(record)
        return [
            self._report(experiment, evidence, samples)
            for (experiment, evidence), samples in sorted(groups.items())
        ]

    @staticmethod
    def _report(
        experiment_id: str,
        evidence: EvidenceKind,
        samples: dict[str, list[ContextMeasurement]],
    ) -> TokenComparisonReport:
        pairs = [compare_sample(sample, samples[sample]) for sample in sorted(samples)]
        complete = all(p.status == "comparable" for p in pairs)
        warnings = [_EVIDENCE_NOTES[evidence]] if evidence in _EVIDENCE_NOTES else []
        before = after = saved = None
        if complete:
            before = sum(p.baseline_tokens or 0 for p in pairs)
            after = sum(p.brief_tokens or 0 for p in pairs)
            saved = before - after
        else:
            statuses = Counter(p.status for p in pairs if p.status != "comparable")
            detail = ", ".join(f"{count} {status}" for status, count in sorted(statuses.items()))
            warnings.append(
                f"{sum(statuses.values())} of {len(pairs)} samples are not comparable "
                f"({detail}); no aggregate totals"
            )
        return TokenComparisonReport(
            experiment_id=experiment_id,
            evidence=evidence,
            pairs=pairs,
            complete=complete,
            baseline_tokens=before,
            brief_tokens=after,
            saved_tokens=saved,
            warnings=warnings,
        )
