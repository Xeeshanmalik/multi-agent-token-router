"""Fallback tier 1 worker: a tool loop over B1's `LocalClient` (FIFO gate, retries, cancel).

Three tools (`read_file`, `search`, `apply_patch`) plus `finish`, all confined to the task
directory. Each turn the model returns ONE schema-constrained JSON action, so no server-side
tool-call parser is needed; tool results go back as user messages (`LocalClient` is text-only).
"""

import contextlib
import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from agentstack.adapters import _common as common
from agentstack.adapters import _result as res
from agentstack.backends.base import BackendBase
from agentstack.cancellation import check_cancelled
from agentstack.config import ReasoningEffort
from agentstack.contracts import AgentResult, ErrorKind, TaskSpec
from agentstack.llm.local_client import (
    CancelToken,
    DeadlineExceededError,
    LocalClient,
    LocalClientError,
    Message,
)

_MAX_SCAN_BYTES = 5_000_000  # read_file never loads more than this from one file
_MAX_LINE_CHARS = 2_000
_MAX_TOOL_OUTPUT = 8_000  # characters of any tool result sent back to the model
_MAX_PATCH_BYTES = 200_000
_TOOL_TIMEOUT_S = 30.0  # per tool call, further capped by the task deadline
_FORBIDDEN_TOP = ".git"


class ToolError(Exception):
    """A tool call was refused or failed; the message goes back to the model."""


class ToolDeadlineError(Exception):
    """The task deadline passed while a tool was running; the run ends as a timeout."""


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


def _tool_limit(deadline: float | None) -> tuple[float, bool]:
    """Return (seconds a tool may run, whether the task deadline is what limits it)."""
    check_cancelled()
    if deadline is None:
        return _TOOL_TIMEOUT_S, False
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ToolDeadlineError("task deadline reached")
    return (remaining, True) if remaining <= _TOOL_TIMEOUT_S else (_TOOL_TIMEOUT_S, False)


def _kill(proc: "subprocess.Popen[bytes]") -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)
    proc.wait(timeout=5)


def _run_bounded(
    argv: list[str], cwd: Path, deadline: float | None, max_out: int, stdin_text: str = ""
) -> tuple[int, str, str, bool]:
    """Run `argv` (no shell) with a wall-clock limit and an output cap.

    Output goes to temp files, so a chatty process cannot fill memory; the process group is
    killed on breach. Returns (exit code, stdout, stderr, stdout_truncated); stdout is cut at
    `max_out` bytes and `stdout_truncated` is True whenever any byte was discarded, however the
    process ended (stderr keeps only its first 2000 bytes and is diagnostic). Raises
    `ToolDeadlineError` if the task deadline cut it short, `ToolError` on the per-tool limit.
    """
    limit, by_deadline = _tool_limit(deadline)
    with (
        tempfile.TemporaryFile() as out,
        tempfile.TemporaryFile() as err,
        tempfile.TemporaryFile() as stdin,
    ):
        stdin.write(stdin_text.encode())
        stdin.seek(0)
        check_cancelled()
        proc = subprocess.Popen(  # noqa: S603
            argv, cwd=cwd, stdin=stdin, stdout=out, stderr=err, start_new_session=True
        )
        try:
            end = time.monotonic() + limit
            truncated = False
            while proc.poll() is None:
                check_cancelled()
                if os.fstat(out.fileno()).st_size > max_out:
                    truncated = True
                    break
                if time.monotonic() >= end:
                    if by_deadline:
                        raise ToolDeadlineError(f"task deadline reached during {argv[0]}")
                    raise ToolError(f"{argv[0]} timed out after {limit:.0f}s")
                time.sleep(0.005)
            check_cancelled()
            if truncated:
                _kill(proc)
            # The final size also catches a process which finished between polls.
            truncated = os.fstat(out.fileno()).st_size > max_out
            out.seek(0)
            err.seek(0)
            stdout = out.read(max_out).decode("utf-8", errors="replace")
            stderr = err.read(2_000).decode("utf-8", errors="replace")
            return proc.returncode, stdout, stderr, truncated
        except BaseException:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                _kill(proc)
            raise


def _clip_output(text: str, footer: str = "") -> str:
    if not footer and len(text) > _MAX_TOOL_OUTPUT:
        footer = "\n[output truncated]"
    return text[: _MAX_TOOL_OUTPUT - len(footer)] + footer


def read_file(
    root: Path, path: str, start: int = 1, end: int | None = None, deadline: float | None = None
) -> str:
    """Return numbered lines `start..end` of a file inside `root`, within fixed bounds.

    At most `_MAX_SCAN_BYTES` are read and `_MAX_TOOL_OUTPUT` characters returned, with
    over-long lines clipped. A footer says where to continue when the output was cut short.
    """
    target = resolve_inside(root, path)
    if not target.is_file():
        raise ToolError(f"not a file: {path}")
    _tool_limit(deadline)
    with target.open("rb") as handle:
        data = handle.read(_MAX_SCAN_BYTES + 1)
    if b"\0" in data[:8192]:
        raise ToolError(f"binary file: {path}")
    oversize = len(data) > _MAX_SCAN_BYTES
    lines = data[:_MAX_SCAN_BYTES].decode("utf-8", errors="replace").splitlines()
    first = max(start, 1)
    shown: list[str] = []
    size = 0
    number = first
    scan_footer = f"\n[file is larger than {_MAX_SCAN_BYTES} bytes; later lines are not readable]"
    reserve = len(f"\n[truncated: call read_file again with start={len(lines) + 1}]")
    budget = _MAX_TOOL_OUTPUT - max(reserve, len(scan_footer) if oversize else 0)
    for number, line in enumerate(lines[first - 1 : end], first):
        text = f"{number}: {line[:_MAX_LINE_CHARS]}"
        needed = len(text) + bool(shown)
        if size + needed > budget:
            return "\n".join(shown) + f"\n[truncated: call read_file again with start={number}]"
        shown.append(text)
        size += needed
    if oversize and (end is None or end > len(lines)):
        return "\n".join(shown) + scan_footer
    return "\n".join(shown)


def search(root: Path, pattern: str, path: str = ".", deadline: float | None = None) -> str:
    """Run ripgrep for `pattern` under `path` (inside `root`); never follows symlinks."""
    target = resolve_inside(root, path)
    if shutil.which("rg") is None:
        raise ToolError("ripgrep (rg) is not installed")
    argv = ["rg", "--no-config", "--line-number", "--no-heading", "--max-count", "20"]
    argv += ["--max-columns", "300", "--max-filesize", "2M", "--glob", "!.git"]
    argv += ["-e", pattern, "--", str(target)]
    code, out, err, truncated = _run_bounded(argv, root, deadline, _MAX_TOOL_OUTPUT)
    if code not in (0, 1) and not truncated:
        raise ToolError(err.strip() or "search failed")
    return _clip_output(out or "no matches", "\n[output truncated]" if truncated else "")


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


def apply_patch(root: Path, patch: str, deadline: float | None = None) -> str:
    """Validate every path in `patch`, run `git apply --check`, then apply it (bounded)."""
    if len(patch.encode()) > _MAX_PATCH_BYTES:
        raise ToolError(f"patch is larger than {_MAX_PATCH_BYTES} bytes; send smaller patches")
    for name in _patch_paths(patch):
        resolve_inside(root, name)
    text = patch if patch.endswith("\n") else patch + "\n"
    for extra in (["--check"], []):
        argv = ["git", "-C", str(root), "apply", *extra, "-"]
        code, _, err, _ = _run_bounded(argv, root, deadline, 1_000, text)
        if code != 0:
            raise ToolError(f"git apply failed: {err.strip()[:500]}")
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
    def _dispatch(
        root: Path, action: _Action, readonly: bool, deadline: float | None = None
    ) -> str:
        """Run one tool and return its text; every failure becomes an `error: ...` result.

        Tool deadlines and request cancellation escape so the run stops and cleans up.
        """
        try:
            check_cancelled()
            if action.tool == "read_file":
                end = action.end if action.end > 0 else None
                return read_file(root, action.path, max(action.start, 1), end, deadline)
            if action.tool == "search":
                return search(root, action.pattern, action.path or ".", deadline)
            if action.tool == "apply_patch" and not readonly:
                return apply_patch(root, action.patch, deadline)
        except ToolError as exc:
            return f"error: {exc}"
        except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
            return f"error: {action.tool} failed ({type(exc).__name__})"
        return f"error: tool {action.tool} is not available"

    def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
        """Loop model turns and tool results until `finish`, the turn cap or the deadline."""
        start = time.monotonic()
        deadline = start + task.timeout_s
        action_cls = _ReadOnlyAction if readonly else _Action
        schema = action_schema(readonly)
        messages: list[Message] = [
            {"role": "system", "content": _PROTOCOL},
            {"role": "user", "content": common.build_prompt(task)},
        ]
        tokens: list[int | None] = [0, 0]
        error: ErrorKind = "none"
        note = ""
        final: dict[str, Any] | None = None
        for _ in range(self._max_turns):
            check_cancelled()
            if time.monotonic() >= deadline:
                error, note = "timeout", "deadline reached"
                break
            try:
                reply = self._client.chat(
                    messages,
                    effort=self._effort,
                    schema=schema,
                    cancel=self._cancel,
                    deadline=deadline,
                )
            except LocalClientError as exc:
                tokens = [None, None]
                note = str(exc)
                timed_out = isinstance(exc, DeadlineExceededError) or "timed out" in note
                error = "timeout" if timed_out else common.classify_error(1, note)
                break
            for index, field in enumerate(("prompt_tokens", "completion_tokens")):
                if (
                    not reply.usage_complete
                    or reply.usage is None
                    or field not in reply.usage.model_fields_set
                ):
                    tokens[index] = None
                elif tokens[index] is not None:
                    tokens[index] = int(tokens[index] or 0) + int(getattr(reply.usage, field))
            messages.append({"role": "assistant", "content": reply.text})
            check_cancelled()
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
            try:
                output = self._dispatch(cwd, action, readonly, deadline)
            except ToolDeadlineError as exc:
                error, note = "timeout", str(exc)
                break
            messages.append(
                {
                    "role": "user",
                    "content": f"Result of {action.tool}:\n{_clip_output(output)}",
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
