"""Plain-task REPL parsing, explicit consent and bounded safe Rich rendering."""

import io
from collections.abc import Iterator

import pytest
from rich.console import Console
from test_m5_mcp_support import FakeService

from agentstack.contracts import RoutingDecision, SurfaceResponse
from agentstack.surfaces.shell import run_shell
from agentstack.surfaces.shell_parse import ShellInputError, parse_line
from agentstack.surfaces.shell_render import safe_text


@pytest.mark.parametrize(
    ("text", "action", "agent", "readonly"),
    [
        ("fix a.py", "delegate", None, False),
        ("@local fix a.py", "delegate", "local", False),
        ("/route @codex plan a.py", "route", "codex", False),
        ("/readonly audit a.py", "delegate", None, True),
    ],
)
def test_plain_tasks_tags_and_route_flags(
    text: str, action: str, agent: str | None, readonly: bool
) -> None:
    result = parse_line(text)
    assert result.action == action
    assert result.agent == agent
    assert result.readonly is readonly


def test_metacharacters_and_quotes_are_preserved_as_task_text() -> None:
    text = "fix '$HOME'; $(touch outside) && echo done"
    assert parse_line(text).task == text


@pytest.mark.parametrize(
    ("text", "action", "task_id", "since"),
    [
        ("/status", "status", None, "7d"),
        ("/status a", "status", "a", "7d"),
        ("/brief a", "brief", "a", "7d"),
        ("/merge a", "merge", "a", "7d"),
        ("/stats 24h", "stats", None, "24h"),
    ],
)
def test_shell_commands_map_to_frozen_requests(
    text: str, action: str, task_id: str | None, since: str
) -> None:
    result = parse_line(text)
    assert (result.action, result.task_id, result.since) == (action, task_id, since)


@pytest.mark.parametrize(
    "text", ["@bad work", "/unknown", "/merge", "/status a b", "/route", "/stats a b"]
)
def test_invalid_commands_are_not_delegated(text: str) -> None:
    with pytest.raises((ShellInputError, ValueError), match=r"Unknown|exactly|ID|required|window"):
        parse_line(text)


def run_lines(service: FakeService, lines: list[str]) -> str:
    reader: Iterator[str] = iter(lines)

    def read(prompt: str) -> str:
        try:
            return next(reader)
        except StopIteration as exc:
            raise EOFError from exc

    output = io.StringIO()
    run_shell(service, read=read, console=Console(file=output, width=120, color_system=None))
    return output.getvalue()


def test_help_empty_and_exit_do_not_call_service() -> None:
    service = FakeService()
    output = run_lines(service, ["", "/help", "/exit", "not reached"])
    assert service.calls == []
    assert "/readonly" in output


def test_repl_routes_progress_and_cost_are_visible() -> None:
    decision = RoutingDecision(
        task_id="a",
        layer="policy",
        agent="codex",
        tier=2,
        readonly=False,
        candidates=["codex"],
        reasons=["chosen"],
        estimated_cost_usd=0.5,
    )
    service = FakeService(response=SurfaceResponse(ok=True, decision=decision))
    output = run_lines(service, ["fix a.py", "/exit"])
    assert "routing: Checking route" in output
    assert "Route: codex tier 2" in output
    assert "$0.50 reservation quote" in output


@pytest.mark.parametrize(
    ("answer", "allowed"), [("", False), ("no", False), ("yes", True), ("Y", True)]
)
def test_confirmation_defaults_to_decline(answer: str, allowed: bool) -> None:
    service = FakeService(ask=True)
    output = run_lines(service, ["work", answer, "/exit"])
    assert service.granted == [allowed]
    assert "Run configured verification" in output
    assert "local command" in output


def test_next_request_does_not_reuse_earlier_consent() -> None:
    service = FakeService(ask=True)
    run_lines(service, ["first", "yes", "second", "", "/exit"])
    assert service.granted == [True, False]


def test_error_text_and_rich_markup_cannot_echo_private_input() -> None:
    service = FakeService()
    service.failure = RuntimeError("PRIVATE-PROMPT")
    output = run_lines(service, ["work", "/exit"])
    assert "PRIVATE-PROMPT" not in output
    assert "Request failed (RuntimeError)" in output


def test_known_secrets_are_redacted_from_surface_response() -> None:
    secret = "sk-" + "x" * 24
    output = run_lines(
        FakeService(response=SurfaceResponse(ok=True, message=secret)), ["work", "/exit"]
    )
    assert secret not in output
    assert "[REDACTED]" in output


def test_private_key_body_and_nonprinting_controls_are_not_displayed() -> None:
    text = "-----BEGIN PRIVATE KEY-----\nPRIVATE-KEY-BODY\n-----END PRIVATE KEY-----\x9b31m\u202e"
    rendered = safe_text(text)
    assert "PRIVATE-KEY-BODY" not in rendered
    assert "\x9b" not in rendered
    assert "\u202e" not in rendered


def test_call_interrupt_stops_repl_without_another_call() -> None:
    service = FakeService()
    service.failure = KeyboardInterrupt()
    output = run_lines(service, ["work", "unreached"])
    assert len(service.calls) == 1
    assert "task state is retained" in output
