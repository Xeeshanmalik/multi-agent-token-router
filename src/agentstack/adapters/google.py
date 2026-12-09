"""Google agent adapter: Antigravity CLI (`agy`) or Gemini CLI, chosen by `google_agent`.

Flags follow docs/cli-contracts.md (agy 1.5.25). The Gemini flags are NOT verified: `gemini` is
not installed on the integration Mac. The agy success shape is verified against a real recording
(tests/fixtures/cli_outputs/agy/); agy error output is unrecorded, so classification relies on
text patterns.
"""

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agentstack.adapters import _common as common
from agentstack.adapters import _result as res
from agentstack.config import GoogleAgent, GoogleAgentSettings
from agentstack.contracts import AgentResult, TaskSpec, worker_result_json_schema

_SESSION_KEYS = ("conversation_id", "conversationId", "session_id", "sessionId")
_GEMINI_SCHEMA_NOTE = (
    "Finish with ONE fenced ```json block holding an object with exactly these keys: "
    "status (done|partial|failed), summary, files_changed, followups."
)


@dataclass(frozen=True)
class ParsedOutput:
    """Fields extracted from one agy/gemini JSON document."""

    response: Any
    structured: Any
    session_id: str | None
    tokens_in: int | None
    tokens_out: int | None
    error: str | None


def _as_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _usage(obj: dict[str, Any]) -> tuple[int | None, int | None]:
    """Read token counts from `usage` (agy guess) or Gemini CLI's `stats.models.*.tokens`."""
    usage = obj.get("usage")
    if isinstance(usage, dict):
        tin = _as_int(usage.get("input_tokens", usage.get("prompt_tokens")))
        tout = _as_int(usage.get("output_tokens", usage.get("completion_tokens")))
        return tin, tout
    models = (obj.get("stats") or {}).get("models") if isinstance(obj.get("stats"), dict) else None
    if not isinstance(models, dict):
        return None, None
    tin_sum = tout_sum = 0
    found = False
    for entry in models.values():
        tokens = entry.get("tokens") if isinstance(entry, dict) else None
        if isinstance(tokens, dict):
            found = True
            tin_sum += _as_int(tokens.get("prompt")) or 0
            tout_sum += _as_int(tokens.get("candidates")) or 0
    return (tin_sum, tout_sum) if found else (None, None)


def parse_output(stdout: str) -> ParsedOutput | None:
    """Parse agy/gemini `--output-format json` stdout; None if it is not a JSON object."""
    obj = res.load_json_lenient(stdout)
    if not isinstance(obj, dict):
        return None
    session = next((str(obj[k]) for k in _SESSION_KEYS if obj.get(k)), None)
    error = obj.get("error")
    status = obj.get("status")
    if not error and isinstance(status, str) and status.upper() != "SUCCESS":
        error = f"status {status}: {obj.get('response', '')}"
    tin, tout = _usage(obj)
    return ParsedOutput(
        response=obj.get("response"),
        structured=obj.get("structured_output"),
        session_id=session,
        tokens_in=tin,
        tokens_out=tout,
        error=json.dumps(error) if error else None,
    )


class GoogleAdapter:
    """Runs `agy -p` (or `gemini -p`) headlessly and returns an `AgentResult`."""

    name = "google"
    tier = 2

    def __init__(
        self,
        agent: GoogleAgent = GoogleAgent.AGY,
        settings: GoogleAgentSettings | None = None,
        model: str | None = None,
        effort: str = "medium",
        runs_dir: Path = res.DEFAULT_RUNS_DIR,
    ) -> None:
        self._agent = agent
        self._settings = settings or GoogleAgentSettings()
        self._model = model
        self._effort = effort
        self._runs_dir = runs_dir

    def available(self) -> bool:
        """Return True if the CLI is on PATH (login failures surface as `auth` at run time)."""
        return shutil.which(self._agent.value) is not None

    def build_argv(
        self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None
    ) -> list[str]:
        """Build the argv; read-only runs map to plan mode plus the sandbox."""
        prompt = common.build_prompt(task)
        if self._agent is GoogleAgent.GEMINI:
            return self._gemini_argv(prompt, readonly)
        schema = json.dumps(worker_result_json_schema())
        argv = ["agy", "-p", prompt, "--output-format", "json", "--json-schema", schema]
        argv += ["--effort", self._effort]
        if readonly:
            argv += ["--mode", "plan", "--sandbox"]
        else:
            mode = "auto" if self._settings.mode == "auto" else "accept-edits"
            argv += ["--mode", mode, "--sandbox"]
        if self._model:
            argv += ["--model", self._model]
        if resume:
            argv += ["--conversation", resume]
        return argv

    def _gemini_argv(self, prompt: str, readonly: bool) -> list[str]:
        argv = ["gemini", "-p", f"{prompt}\n\n{_GEMINI_SCHEMA_NOTE}", "--output-format", "json"]
        argv += ["--approval-mode", "plan" if readonly else "auto_edit"]
        if readonly:
            argv.append("--sandbox")
        if self._model:
            argv += ["-m", self._model]
        return argv

    def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
        """Run the task in `cwd` and normalize the outcome."""
        argv = self.build_argv(task, cwd, readonly, resume)
        proc = common.run_process(argv, cwd, task.timeout_s)
        raw_path = res.save_run(self._runs_dir, task.id, argv, proc)
        parsed_out = parse_output(proc.stdout)
        text = f"{proc.stderr}\n{parsed_out.error if parsed_out and parsed_out.error else ''}"
        kind = common.classify_error(proc.returncode, text, proc.timed_out)
        if kind == "none" and parsed_out is not None and parsed_out.error:
            kind = common.classify_error(1, text, False)
        fallback = text.strip() or proc.stdout
        if kind != "none" and res.is_unknown_model(text):
            fallback = f"unknown model slug: {self._model}. {fallback}"
        worker = None
        if parsed_out is not None:
            worker = res.parse_worker_result(parsed_out.structured)
            worker = worker or res.parse_worker_result(parsed_out.response)
        return res.build_result(
            proc=proc,
            parsed=worker,
            error_kind=kind,
            fallback_text=fallback,
            cwd=cwd,
            raw_path=raw_path,
            session_id=parsed_out.session_id if parsed_out else None,
            tokens_in=parsed_out.tokens_in if parsed_out else None,
            tokens_out=parsed_out.tokens_out if parsed_out else None,
            cost_usd=common.estimate_cost(
                self._model,
                parsed_out.tokens_in if parsed_out else None,
                parsed_out.tokens_out if parsed_out else None,
            ),
        )
