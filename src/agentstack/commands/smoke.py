"""Consent-gated adapter smoke checks in an empty scratch repository."""

import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from rich.console import Console

from agentstack.adapters._common import redact
from agentstack.adapters.builtin_local import BuiltinLocalAdapter
from agentstack.adapters.claude_code import ClaudeCodeAdapter
from agentstack.adapters.codex import CodexAdapter
from agentstack.adapters.google import GoogleAdapter
from agentstack.adapters.qwen_local import QwenLocalAdapter
from agentstack.backends.base import BackendBase
from agentstack.config import Config, GoogleAgent
from agentstack.consent import confirm
from agentstack.contracts import Adapter, TaskSpec
from agentstack.llm.local_client import LocalClient, resolve_concurrency


@dataclass(frozen=True)
class SmokeResult:
    """The outcome of checking one CLI or the built-in local worker."""

    name: str
    status: Literal["passed", "failed", "skipped", "declined"]
    detail: str


def _candidates(
    config: Config, backend: BackendBase, client: LocalClient, repo: Path, runs_dir: Path
) -> list[tuple[str, str | None, Adapter]]:
    return [
        (
            "claude", "claude",
            ClaudeCodeAdapter(config.agents.claude, runs_dir, trusted=config.is_repo_trusted(repo)),
        ),
        ("codex", "codex", CodexAdapter(config.agents.codex, runs_dir)),
        (
            "agy", "agy",
            GoogleAdapter(GoogleAgent.AGY, config.agents.google, runs_dir=runs_dir),
        ),
        (
            "gemini", "gemini",
            GoogleAdapter(GoogleAgent.GEMINI, config.agents.google, runs_dir=runs_dir),
        ),
        (
            "qwen", "qwen",
            QwenLocalAdapter(backend.model_id(), backend.endpoint(), runs_dir=runs_dir),
        ),
        (
            "builtin_local", None,
            BuiltinLocalAdapter(
                client, backend.health,
                reasoning_effort=config.reasoning_effort.tier1, runs_dir=runs_dir,
            ),
        ),
    ]  # fmt: skip


def run_smoke(
    config: Config,
    backend: BackendBase,
    total_ram_gb: float,
    runs_dir: Path,
    *,
    yes: bool,
    console: Console,
) -> list[SmokeResult]:
    """Check installed adapters read-only after consent; never start or download a model.

    Cloud charges depend on CLI model/account settings. Only Claude has a native USD cap;
    all checks also have a 60-second task timeout. Raw artifacts stay in `runs_dir`.
    """
    runs_dir = runs_dir.resolve()
    results: list[SmokeResult] = []
    client = LocalClient(
        backend.endpoint(),
        backend.model_id(),
        backend.reasoning_params,
        max_concurrency=resolve_concurrency(config.local.max_concurrency, total_ram_gb),
        timeout_s=60,
        retries=0,
    )
    try:
        with tempfile.TemporaryDirectory(prefix="agentstack-smoke-") as temp:
            repo = Path(temp).resolve()
            subprocess.run(  # noqa: S603
                ["git", "init", "-q", str(repo)],  # noqa: S607
                check=True,
                capture_output=True,
                timeout=10,
            )
            for name, binary, adapter in _candidates(config, backend, client, repo, runs_dir):
                if binary is not None and shutil.which(binary) is None:
                    results.append(SmokeResult(name, "skipped", "CLI not installed"))
                    continue
                local = name in ("qwen", "builtin_local")
                if local and not backend.health():
                    results.append(SmokeResult(name, "skipped", "local model is not running"))
                    continue
                cap = min(config.budgets.per_task_usd_max, 0.5)
                cost = (
                    "$0, local inference"
                    if local
                    else f"paid tokens; cost unknown until completion; Claude cap ${cap:.2f}"
                    if name == "claude"
                    else "paid tokens; cost unknown until completion; CLI has no USD cap"
                )
                if not confirm(
                    f"Run one read-only {name} smoke task", cost, yes=yes, console=console
                ):
                    results.append(SmokeResult(name, "declined", "consent required"))
                    continue
                task = TaskSpec(
                    id=f"smoke-{name}",
                    text=(
                        "Do not use tools or change files. Return the worker result with "
                        'status done, summary "ok", files_changed [] and followups [].'
                    ),
                    timeout_s=60,
                    max_usd=cap,
                )
                try:
                    result = adapter.run(task, repo, readonly=True, resume=None)
                    passed = (
                        result.ok
                        and result.worker_status == "done"
                        and result.error_kind == "none"
                        and not result.files_changed
                    )
                    detail = (
                        f"{result.error_kind}: {result.summary}; raw: {result.raw_path}"
                        if not passed
                        else f"raw: {result.raw_path}"
                    )
                    results.append(
                        SmokeResult(name, "passed" if passed else "failed", redact(detail))
                    )
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                    results.append(SmokeResult(name, "failed", redact(str(exc))))
    finally:
        client.close()
    return results
