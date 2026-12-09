"""Tier 1 local worker: Qwen Code (`qwen`) pointed at the local OpenAI-compatible server.

Flags follow docs/cli-contracts.md (qwen 0.29.5): positional one-shot prompt, `-o json`,
`--json-schema`, `--approval-mode plan|auto-edit`. The JSON document shape is parsed leniently
because no real output has been recorded yet (see tests/fixtures/cli_outputs/qwen/README.md).
`OPENAI_*` variables go into the subprocess environment only.
"""

import json
import os
import shutil
from pathlib import Path
from typing import Any

import httpx

from agentstack.adapters import _common as common
from agentstack.adapters import _result as res
from agentstack.contracts import AgentResult, TaskSpec, worker_result_json_schema

DEFAULT_BASE_URL = "http://127.0.0.1:8000/v1"
_LIMIT_EXIT = 55


def _result_document(stdout: str) -> dict[str, Any] | None:
    """Return the final result object from qwen JSON output (an object, or a list of events)."""
    data = res.load_json_lenient(stdout)
    if isinstance(data, dict):
        return data
    if isinstance(data, list):
        for item in reversed(data):
            if isinstance(item, dict) and item.get("type") == "result":
                return item
    return None


def _tokens(doc: dict[str, Any]) -> tuple[int | None, int | None]:
    usage = doc.get("usage")
    if not isinstance(usage, dict):
        return None, None

    def pick(*keys: str) -> int | None:
        for key in keys:
            value = usage.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                return value
        return None

    return pick("input_tokens", "prompt_tokens"), pick("output_tokens", "completion_tokens")


class QwenLocalAdapter:
    """Runs `qwen` headlessly against the local model server; cost is always $0."""

    name = "local"
    tier = 1

    def __init__(
        self,
        model: str,
        base_url: str = DEFAULT_BASE_URL,
        runs_dir: Path = res.DEFAULT_RUNS_DIR,
        max_tool_calls: int = 60,
        client: httpx.Client | None = None,
    ) -> None:
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._runs_dir = runs_dir
        self._max_tool_calls = max_tool_calls
        self._client = client

    def available(self) -> bool:
        """Return True if `qwen` is installed and the local server answers `GET /models`."""
        if shutil.which("qwen") is None:
            return False
        url = f"{self._base_url}/models"
        try:
            if self._client is not None:  # injected clients belong to the caller
                return self._client.get(url).is_success
            with httpx.Client(timeout=2.0) as client:  # closed on every path, errors included
                return client.get(url).is_success
        except httpx.HTTPError:
            return False

    def build_argv(
        self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None
    ) -> list[str]:
        """Build the argv; read-only runs use `--approval-mode plan`."""
        argv = ["qwen", common.build_prompt(task), "-o", "json"]
        argv += ["--json-schema", json.dumps(worker_result_json_schema())]
        argv += ["--approval-mode", "plan" if readonly else "auto-edit"]
        argv += ["--auth-type", "openai", "--max-tool-calls", str(self._max_tool_calls)]
        if resume:
            argv += ["--resume", resume]
        return argv

    def _env(self) -> dict[str, str]:
        return {
            **os.environ,
            "OPENAI_BASE_URL": self._base_url,
            "OPENAI_API_KEY": "local",
            "OPENAI_MODEL": self._model,
        }

    def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
        """Run the task in `cwd` and normalize the outcome."""
        argv = self.build_argv(task, cwd, readonly, resume)
        proc = common.run_process(argv, cwd, task.timeout_s, self._env())
        raw_path = res.save_run(self._runs_dir, task.id, argv, proc)
        doc = _result_document(proc.stdout)
        text = proc.stderr
        kind = common.classify_error(proc.returncode, text, proc.timed_out)
        if kind == "none" and doc is not None and doc.get("is_error"):
            kind = common.classify_error(1, f"{text} {doc.get('result', '')}", False)
        fallback = text.strip() or str(doc.get("result", "")) if doc else text.strip()
        if proc.returncode == _LIMIT_EXIT:
            fallback = f"qwen stopped at its tool-call or wall-time limit. {fallback}"
        worker = None
        if doc is not None:
            worker = res.parse_worker_result(doc.get("structured_output"))
            if worker is None:
                worker = res.parse_worker_result(doc.get("result"))
        tin, tout = _tokens(doc) if doc else (None, None)
        session = doc.get("session_id") if doc else None
        return res.build_result(
            proc=proc,
            parsed=worker,
            error_kind=kind,
            fallback_text=fallback or proc.stdout,
            cwd=cwd,
            raw_path=raw_path,
            session_id=session if isinstance(session, str) else None,
            tokens_in=tin,
            tokens_out=tout,
            cost_usd=0.0,
        )
