"""M6 CLI composition: inspect/approve a bounded batch, then use guarded golden execution."""

import hashlib
import sys
import uuid
from pathlib import Path

import typer

from agentstack.adapters._common import redact
from agentstack.config import load_config
from agentstack.consent import confirm
from agentstack.director.runtime import telemetry_path
from agentstack.director.runtime_context import repository_root
from agentstack.eval.executor import LocalGoldenExecutor, validate_refs


def _approve_verify(command: str) -> bool:
    if not sys.stdin.isatty():
        typer.echo("Verification approval requires an interactive terminal.", err=True)
        return False
    return confirm(
        f"Run golden verification: {redact(command)}", "local command execution", yes=False
    )


def evaluate(golden: Path | None, yes: bool) -> None:
    """Run the explicitly selected batch, preserving consent and unknown-cost evidence."""
    if not yes:
        raise typer.BadParameter("eval requires --yes for the selected agent-call batch")
    from agentstack.eval.golden import load_golden
    from agentstack.eval.render import render_eval
    from agentstack.eval.runner import GoldenRunner
    from agentstack.telemetry.adaptive_metrics import SqliteAdaptiveMetricsStore

    try:
        repo = repository_root(Path.cwd())
        suite = load_golden(golden if golden is not None else repo / ".agentstack" / "golden.yaml")
        validate_refs(repo, suite)
        config = load_config(repo)
        cap = config.budgets.per_task_usd_max
        confirm(
            f"Evaluate {len(suite.cases)} cases (CLI default models; fallback/review included)",
            f"${cap:.2f} task admission cap each; daily/hourly limits apply; actual cost may be "
            "unknown and Codex/Google have no native USD billing cap",
            yes=True,
        )
        run_id = "golden-" + uuid.uuid4().hex
        executor = LocalGoldenExecutor(
            repo, config, suite, run_id=run_id, paid_approved=True, approve_verify=_approve_verify
        )
        store = SqliteAdaptiveMetricsStore(telemetry_path())
        runner = GoldenRunner(
            repo_hash=hashlib.sha256(str(repo).encode()).hexdigest(), evidence=executor.evidence
        )
        report = runner.run(
            suite,
            run_id=run_id,
            execute=executor,
            approve_verify=executor.approve_verify,
            record_run=store.record_run,
            record_case=store.record_case,
        )
        typer.echo(render_eval(report))
        if report.run.status != "completed" or any(
            case.status != "passed" for case in report.cases
        ):
            raise typer.Exit(1)
    except typer.Exit:
        raise
    except KeyboardInterrupt:
        typer.echo("Evaluation interrupted; partial receipts and costs retained.", err=True)
        raise typer.Exit(130) from None
    except Exception as exc:
        typer.echo(
            "Evaluation failed; inspect the manifest, local refs and recorded metadata.", err=True
        )
        raise typer.Exit(1) from exc
