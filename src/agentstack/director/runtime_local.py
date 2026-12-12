"""Runtime local services: one client/gate for classification, answers and workers."""

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from agentstack.adapters import _common as common
from agentstack.adapters import _result as results
from agentstack.adapters.builtin_local import BuiltinLocalAdapter
from agentstack.adapters.qwen_local import QwenLocalAdapter
from agentstack.backends.factory import build_backend
from agentstack.config import Config
from agentstack.contracts import AgentResult, TaskSpec, worker_result_json_schema
from agentstack.director.context_artifacts import read_brief
from agentstack.hardware import detect
from agentstack.llm.local_client import FifoGate, LocalClient, LocalClientError, resolve_concurrency
from agentstack.models import RegistryError, load_registry, select_plan


@dataclass(frozen=True)
class LocalServices:
    """The owned client and gate, with a non-starting health check."""

    client: LocalClient
    gate: FifoGate
    healthy: Callable[[], bool]
    endpoint: str


def local_services(config: Config, repo: Path) -> LocalServices | None:
    """Connect to the configured backend without starting it, pulling or loading weights."""
    hardware = detect()
    try:
        plan = select_plan(load_registry(), hardware, config.gpu, config.engine, config.local_model)
    except RegistryError:
        return None  # Cloud-only is valid when this machine has no suitable local profile.
    backend = build_backend(plan, repo / ".agentstack")
    gate = FifoGate(resolve_concurrency(config.local.max_concurrency, hardware.total_ram_gb))
    client = LocalClient(
        backend.endpoint(), backend.model_id(), backend.reasoning_params, gate=gate
    )
    return LocalServices(client, gate, backend.health, backend.endpoint())


class LocalWorker:
    """Prefer Qwen Code when installed/healthy; otherwise use the built-in worker.

    External Qwen owns the same FIFO permit for its entire run. Built-in model turns use
    the supplied client's gate themselves; they must not acquire that permit twice.
    """

    name = "local"
    tier = 1

    def __init__(self, services: LocalServices, config: Config, runs_dir: Path) -> None:
        self._services = services
        self._qwen = QwenLocalAdapter(services.client.model, services.endpoint, runs_dir)
        self._builtin = BuiltinLocalAdapter(
            services.client, services.healthy, config.reasoning_effort.tier1, runs_dir=runs_dir
        )
        self._use_qwen = False

    def available(self) -> bool:
        """Check local health and choose the tool worker without starting any server."""
        if not self._services.healthy():
            return False
        self._use_qwen = self._qwen.available()
        return True

    def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
        """Run one worker under the shared admission gate and the remaining timeout."""
        if not self._use_qwen:
            return self._builtin.run(task, cwd, readonly, resume)
        deadline = time.monotonic() + task.timeout_s
        self._services.gate.acquire(task.timeout_s)
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise LocalClientError("deadline reached while waiting for the local worker")
            spec = task.model_copy(update={"timeout_s": remaining})
            return self._qwen.run(spec, cwd, readonly, resume)
        finally:
            self._services.gate.release()


class LocalAnswer:
    """A distinct tier-0 structured answer with no tool execution or worktree."""

    name = "local"
    tier = 0

    def __init__(self, services: LocalServices, config: Config, runs_dir: Path) -> None:
        self._services = services
        self._effort = config.reasoning_effort.tier0
        self._runs = runs_dir

    def available(self) -> bool:
        """Check the already-running backend without starting it."""
        return self._services.healthy()

    def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
        """Answer the task through the same local client; preserve usage and raw evidence."""
        started = time.monotonic()
        text = task.text
        if task.brief_path is not None:
            text += "\n\n" + read_brief(task.brief_path).decode("utf-8")
        result = self._services.client.chat(
            [
                {
                    "role": "system",
                    "content": "Answer without tools. Return the required JSON. "
                    "Use status done, summary <=150 words, empty files_changed/followups.",
                },
                {"role": "user", "content": text},
            ],
            effort=self._effort,
            schema=worker_result_json_schema(),
            max_tokens=1024,
            deadline=started + task.timeout_s,
        )
        proc = common.ProcessOutput(0, result.text, "", time.monotonic() - started)
        raw = results.save_run(self._runs, task.id, ["local-answer"], proc)
        usage = result.usage if result.usage_complete else None
        return results.build_result(
            proc=proc,
            parsed=results.parse_worker_result(result.text),
            error_kind="none",
            fallback_text="local answer did not match the worker schema",
            cwd=cwd,
            raw_path=raw,
            session_id=None,
            tokens_in=usage.prompt_tokens
            if usage and "prompt_tokens" in usage.model_fields_set
            else None,
            tokens_out=usage.completion_tokens
            if usage and "completion_tokens" in usage.model_fields_set
            else None,
            cost_usd=0.0,
        )
