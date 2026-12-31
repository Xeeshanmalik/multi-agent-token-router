"""Pure Beta-table qualification and cost estimates for adaptive routing."""

from agentstack.contracts import BanditCell


def posterior_mean(cell: BanditCell) -> float:
    """Return the Beta(1,1) posterior mean without counting priors as samples."""
    return cell.alpha / (cell.alpha + cell.beta)


def qualifies(cell: BanditCell, *, min_samples: int, success_threshold: float) -> bool:
    """Require labeled evidence, sufficient success and a complete cost history."""
    return (
        cell.samples >= min_samples
        and posterior_mean(cell) >= success_threshold
        and cell.known_cost_samples == cell.samples
        and cell.unknown_cost_samples == 0
        and cell.mean_cost_usd is not None
    )


def expected_cost_per_success(cell: BanditCell) -> float | None:
    """Return estimated mean cost per success, or None without complete costs."""
    mean = cell.mean_cost_usd
    if mean is None or cell.unknown_cost_samples:
        return None
    return mean / posterior_mean(cell)
