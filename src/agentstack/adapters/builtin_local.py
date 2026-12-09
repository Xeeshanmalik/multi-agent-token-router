"""Fallback tier 1 worker: a direct tool-calling loop against the local OpenAI-compatible server.

Three tools (`read_file`, `search`, `apply_patch`) plus `finish`, all confined to the task
directory. Uses plain `httpx`; switching to `agentstack.llm.local_client` (B1) is a follow-up.
"""

import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx

from agentstack.adapters import _common as common
from agentstack.adapters import _result as res
from agentstack.config import ReasoningEffort
from agentstack.contracts import AgentResult, ErrorKind, TaskSpec, worker_result_json_schema

DEFAULT_BASE_URL = "http://127.0.0.1:8000/v1"
_MAX_READ_BYTES = 100_000
_MAX_TOOL_OUTPUT = 8_000
_FORBIDDEN_TOP = ".git"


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


def _tool_schemas(readonly: bool) -> list[dict[str, Any]]:
    def fn(name: str, desc: str, props: dict[str, Any], req: list[str]) -> dict[str, Any]:
        params = {"type": "object", "properties": props, "required": req}
        return {
            "type": "function",
            "function": {"name": name, "description": desc, "parameters": params},
        }

    string = {"type": "string"}
    tools = [
        fn(
            "read_file",
            "Read a file with line numbers.",
            {"path": string, "start": {"type": "integer"}, "end": {"type": "integer"}},
            ["path"],
        ),
        fn("search", "Ripgrep search.", {"pattern": string, "path": string}, ["pattern"]),
    ]
    if not readonly:
        tools.append(fn("apply_patch", "Apply a unified diff.", {"patch": string}, ["patch"]))
    finish_params = worker_result_json_schema()
    tools.append(
        {
            "type": "function",
            "function": {
                "name": "finish",
                "description": "End the task with the structured result.",
                "parameters": finish_params,
            },
        }
    )
    return tools


class BuiltinLocalAdapter:
    """Tool-calling worker over the local server; cost is always $0."""

    name = "local"
    tier = 1

    def __init__(
        self,
        model: str,
        base_url: str = DEFAULT_BASE_URL,
        reasoning_effort: ReasoningEffort = "low",
        max_turns: int = 20,
        runs_dir: Path = res.DEFAULT_RUNS_DIR,
        client: httpx.Client | None = None,
    ) -> None:
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._effort = reasoning_effort
        self._max_turns = max_turns
        self._runs_dir = runs_dir
        self._client = client or httpx.Client()

    def available(self) -> bool:
        """Return True if the local server answers `GET /models`."""
        try:
            return self._client.get(f"{self._base_url}/models", timeout=2.0).is_success
        except httpx.HTTPError:
            return False

    def _dispatch(self, root: Path, name: str, args: dict[str, Any], readonly: bool) -> str:
        try:
            if name == "read_file":
                return read_file(
                    root, str(args["path"]), int(args.get("start", 1)), args.get("end")
                )
            if name == "search":
                return search(root, str(args["pattern"]), str(args.get("path", ".")))
            if name == "apply_patch" and not readonly:
                return apply_patch(root, str(args["patch"]))
        except (KeyError, TypeError, ValueError) as exc:
            return f"error: bad arguments: {exc}"
        except ToolError as exc:
            return f"error: {exc}"
        return f"error: unknown tool {name}"

    def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
        """Loop model calls and tool results until `finish`, the turn cap or the deadline."""
        start = time.monotonic()
        messages: list[dict[str, Any]] = [{"role": "user", "content": common.build_prompt(task)}]
        tools = _tool_schemas(readonly)
        tokens = [0, 0]
        error: ErrorKind = "none"
        note = ""
        final: Any = None
        for _ in range(self._max_turns):
            remaining = task.timeout_s - (time.monotonic() - start)
            if remaining <= 0:
                error, note = "timeout", "deadline reached"
                break
            body = {
                "model": self._model,
                "messages": messages,
                "tools": tools,
                "reasoning_effort": self._effort,
            }
            try:
                resp = self._client.post(
                    f"{self._base_url}/chat/completions", json=body, timeout=remaining
                )
            except httpx.TimeoutException:
                error, note = "timeout", "model call timed out"
                break
            except httpx.HTTPError as exc:
                error, note = "crash", f"local server unreachable: {exc}"
                break
            if not resp.is_success:
                error = common.classify_error(1, f"{resp.status_code} {resp.text}", False)
                note = f"HTTP {resp.status_code}: {resp.text[:200]}"
                break
            payload = resp.json()
            usage = payload.get("usage") or {}
            tokens[0] += int(usage.get("prompt_tokens") or 0)
            tokens[1] += int(usage.get("completion_tokens") or 0)
            message = payload["choices"][0]["message"]
            calls = message.get("tool_calls") or []
            if not calls:
                final = message.get("content") or ""
                break
            messages.append(
                {"role": "assistant", "content": message.get("content"), "tool_calls": calls}
            )
            finished = False
            for call in calls:
                fname = call["function"]["name"]
                try:
                    args = json.loads(call["function"].get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                if fname == "finish":
                    final, finished = args, True
                    output = "done"
                else:
                    output = self._dispatch(cwd, fname, args, readonly)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": output[:_MAX_TOOL_OUTPUT],
                    }
                )
            if finished:
                break
        else:
            error, note = "crash", f"no result after {self._max_turns} turns"
        duration = time.monotonic() - start
        proc = common.ProcessOutput(
            0 if error == "none" else 1, "", note, duration, error == "timeout"
        )
        raw_path = res.save_run(self._runs_dir, task.id, ["builtin_local", self._model], proc)
        (raw_path / "messages.json").write_text(
            common.redact(json.dumps(messages)), encoding="utf-8"
        )
        return res.build_result(
            proc=proc,
            parsed=res.parse_worker_result(final),
            error_kind=error,
            fallback_text=note or (final if isinstance(final, str) else ""),
            cwd=cwd,
            raw_path=raw_path,
            session_id=None,
            tokens_in=tokens[0],
            tokens_out=tokens[1],
            cost_usd=0.0,
        )
