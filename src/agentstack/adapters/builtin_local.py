"""Fallback tier 1 worker: a tool loop over B1's `LocalClient` (FIFO gate, retries, cancel).

Three tools (`read_file`, `search`, `apply_patch`) plus `finish`, all confined to the task
directory. Each turn the model returns ONE schema-constrained JSON action, so no server-side
tool-call parser is needed; tool results go back as user messages (`LocalClient` is text-only).
"""

import json
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from agentstack.adapters import _common as common
from agentstack.adapters import _result as res
from agentstack.backends.base import BackendBase
from agentstack.config import ReasoningEffort
from agentstack.contracts import AgentResult, ErrorKind, TaskSpec
from agentstack.llm.local_client import CancelToken, LocalClient, LocalClientError, Message

_MAX_READ_BYTES = 100_000
_MAX_TOOL_OUTPUT = 8_000
_FORBIDDEN_TOP = ".git"
_RESULT_FIELDS = {"status", "summary", "files_changed", "followups"}


class ToolError(Exception):
    """A tool call was refused or failed; the message goes back to the model."""


def resolve_inside(root: Path, rel: str) -> Path:
    """Resolve `rel` under `root`; refuse anything outside it, and anything inside `.git`."""
    root = root.resolve()
    target = (root / rel).resolve()
    try:
        parts = target.relative_to(root).parts
    except ValueError:
        raise ToolError(f"path outside the task directory: {rel}") from None
    if parts and parts[0] == _FORBIDDEN_TOP:
        raise ToolError(f"path not allowed: {rel}")
    return target


def read_file(root: Path, path: str, start: int = 1, end: int | None = None) -> str:
    """Return numbered lines `start..end` of a file inside `root`."""
    target = resolve_inside(root, path)
    if not target.is_file():
        raise ToolError(f"not a file: {path}")
    data = target.read_bytes()[:_MAX_READ_BYTES].decode("utf-8", errors="replace")
    lines = data.splitlines()
    chosen = lines[max(start, 1) - 1 : end]
    return "\n".join(f"{i}: {line}" for i, line in enumerate(chosen, max(start, 1)))


def search(root: Path, pattern: str, path: str = ".") -> str:
    """Run ripgrep for `pattern` under `path` (inside `root`); never follows symlinks."""
    target = resolve_inside(root, path)
    if shutil.which("rg") is None:
        raise ToolError("ripgrep (rg) is not installed")
    argv = ["rg", "--no-config", "--line-number", "--no-heading", "--max-count", "20"]
    argv += ["--glob", "!.git", "-e", pattern, "--", str(target)]
    done = subprocess.run(  # noqa: S603
        argv, cwd=root, capture_output=True, text=True, check=False, timeout=30
    )
    if done.returncode not in (0, 1):
        raise ToolError(done.stderr.strip() or "search failed")
    return done.stdout[:_MAX_TOOL_OUTPUT] or "no matches"


def _patch_paths(patch: str) -> set[str]:
    """Collect every file path a unified diff names; reject symlink and mode tricks."""
    paths: set[str] = set()
    for line in patch.splitlines():
        if "120000" in line and "mode" in line:
            raise ToolError("symlinks are not allowed in patches")
        if line.startswith(("--- ", "+++ ")):
            name = line[4:].split("\t")[0].strip()
            if name != "/dev/null":
                paths.add(name.removeprefix("a/").removeprefix("b/"))
        elif line.startswith(("rename from ", "rename to ", "copy from ", "copy to ")):
            paths.add(line.split(" ", 2)[2].strip())
    if not paths:
        raise ToolError("patch names no files; send a unified diff")
    return paths


def apply_patch(root: Path, patch: str) -> str:
    """Validate every path in `patch`, run `git apply --check`, then apply it."""
    for name in _patch_paths(patch):
        resolve_inside(root, name)
    base = ["git", "-C", str(root), "apply"]
    for extra in (["--check"], []):
        done = subprocess.run(  # noqa: S603
            [*base, *extra, "-"],
            input=patch if patch.endswith("\n") else patch + "\n",
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode != 0:
            raise ToolError(f"git apply failed: {done.stderr.strip()[:500]}")
    return "patch applied"


class _Action(BaseModel):
    """One model turn. Every field is required (strict schemas); unused ones stay empty."""

    model_config = ConfigDict(extra="forbid")

    tool: Literal["read_file", "search", "apply_patch", "finish"]
    path: str
    start: int
    end: int
    pattern: str
    patch: str
    status: Literal["done", "partial", "failed"]
    summary: str
    files_changed: list[str]
    followups: list[str]


class _ReadOnlyAction(_Action):
    """Same as `_Action` but `apply_patch` is not a legal choice."""

    tool: Literal["read_file", "search", "finish"]


_PROTOCOL = """\
You work through tools. Reply with exactly ONE JSON object per turn and nothing else.
Set "tool" to one of:
- read_file: uses path, start, end (1-based lines; 0 means whole file / to the end).
- search: uses pattern and path ("" means the whole task directory).
- apply_patch: uses patch, a unified diff with a/ b/ prefixes (not available if read-only).
- finish: uses status, summary (<=150 words), files_changed, followups. Call it when done.
Fields a tool does not use must be "" (strings), 0 (numbers) or [] (lists); status "done".
Tool results arrive in the next message. Paths stay inside the task directory."""


def action_schema(readonly: bool) -> dict[str, Any]:
    """JSON schema for one action, with `tool` first so it is chosen before its arguments."""
    schema = (_ReadOnlyAction if readonly else _Action).model_json_schema()
    props = schema["properties"]
    schema["properties"] = {
        "tool": props["tool"],
        **{k: v for k, v in props.items() if k != "tool"},
    }
    return schema


class BuiltinLocalAdapter:
    """Tool-calling worker over the local server; cost is always $0."""

    name = "local"
    tier = 1

    def __init__(
        self,
        client: LocalClient,
        is_healthy: Callable[[], bool],
        reasoning_effort: ReasoningEffort = "low",
        max_turns: int = 20,
        runs_dir: Path = res.DEFAULT_RUNS_DIR,
        cancel: CancelToken | None = None,
    ) -> None:
        self._client = client
        self._is_healthy = is_healthy
        self._effort = reasoning_effort
        self._max_turns = max_turns
        self._runs_dir = runs_dir
        self._cancel = cancel

    @classmethod
    def from_backend(
        cls,
        backend: BackendBase,
        max_concurrency: int = 1,
        **kwargs: Any,
    ) -> "BuiltinLocalAdapter":
        """Build the adapter and its `LocalClient` from a running backend."""
        client = LocalClient(
            backend.endpoint(),
            backend.model_id(),
            backend.reasoning_params,
            max_concurrency=max_concurrency,
        )
        return cls(client, backend.health, **kwargs)

    def available(self) -> bool:
        """Return True if the local server answers `GET /v1/models`."""
        return self._is_healthy()

    @staticmethod
    def _dispatch(root: Path, action: _Action, readonly: bool) -> str:
        try:
            if action.tool == "read_file":
                end = action.end if action.end > 0 else None
                return read_file(root, action.path, max(action.start, 1), end)
            if action.tool == "search":
                return search(root, action.pattern, action.path or ".")
            if action.tool == "apply_patch" and not readonly:
                return apply_patch(root, action.patch)
        except ToolError as exc:
            return f"error: {exc}"
        return f"error: tool {action.tool} is not available"

    def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
        """Loop model turns and tool results until `finish`, the turn cap or the deadline."""
        start = time.monotonic()
        action_cls = _ReadOnlyAction if readonly else _Action
        schema = action_schema(readonly)
        messages: list[Message] = [
            {"role": "system", "content": _PROTOCOL},
            {"role": "user", "content": common.build_prompt(task)},
        ]
        tokens = [0, 0]
        error: ErrorKind = "none"
        note = ""
        final: dict[str, Any] | None = None
        for _ in range(self._max_turns):
            if time.monotonic() - start >= task.timeout_s:
                error, note = "timeout", "deadline reached"
                break
            try:
                reply = self._client.chat(
                    messages,
                    effort=self._effort,
                    schema=schema,
                    cancel=self._cancel,
                    deadline=start + task.timeout_s,
                )
            except LocalClientError as exc:
                note = str(exc)
                error = "timeout" if "timed out" in note else common.classify_error(1, note)
                break
            if reply.usage is not None:
                tokens[0] += reply.usage.prompt_tokens
                tokens[1] += reply.usage.completion_tokens
            messages.append({"role": "assistant", "content": reply.text})
            try:
                action = action_cls.model_validate_json(reply.text)
            except ValidationError as exc:
                messages.append({"role": "user", "content": f"Invalid action: {exc.errors()[:2]}"})
                continue
            if action.tool == "finish":
                final = action.model_dump(
                    include={"status", "summary", "files_changed", "followups"}
                )
                break
            output = self._dispatch(cwd, action, readonly)
            messages.append(
                {
                    "role": "user",
                    "content": f"Result of {action.tool}:\n{output[:_MAX_TOOL_OUTPUT]}",
                }
            )
        else:
            error, note = "crash", f"no result after {self._max_turns} turns"
        proc = common.ProcessOutput(
            0 if error == "none" else 1, "", note, time.monotonic() - start, error == "timeout"
        )
        raw_path = res.save_run(
            self._runs_dir, task.id, ["builtin_local", self._client.model], proc
        )
        (raw_path / "messages.json").write_text(
            common.redact(json.dumps(messages)), encoding="utf-8"
        )
        return res.build_result(
            proc=proc,
            parsed=res.parse_worker_result(final),
            error_kind=error,
            fallback_text=note,
            cwd=cwd,
            raw_path=raw_path,
            session_id=None,
            tokens_in=tokens[0],
            tokens_out=tokens[1],
            cost_usd=0.0,
        )
