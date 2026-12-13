"""Protocol discovery, validation and bounded stdio behavior, without real agents."""

import io
import json

import pytest
from test_m5_mcp_support import FakeService, call, initialization, run_messages

from agentstack.contracts import SurfaceResponse, TaskStatus, TaskView
from agentstack.surfaces import mcp_io
from agentstack.surfaces.mcp import serve_stdio


def test_initialize_discovery_and_all_tool_shapes() -> None:
    service = FakeService()
    messages = [*initialization(), {"jsonrpc": "2.0", "id": 3, "method": "tools/list"}]
    replies = run_messages(service, messages)
    assert replies[0]["result"]["protocolVersion"] == "2025-11-25"
    tools = replies[1]["result"]["tools"]
    assert {tool["name"] for tool in tools} == {
        "route",
        "delegate",
        "status",
        "brief",
        "merge",
        "stats",
    }
    assert all(tool["inputSchema"]["additionalProperties"] is False for tool in tools)
    assert service.calls == []


@pytest.mark.parametrize("version", ["2025-11-25", "2025-06-18", "2024-11-05"])
def test_supported_versions_are_negotiated_exactly(version: str) -> None:
    replies = run_messages(FakeService(), initialization(version=version))
    assert replies[0]["result"]["protocolVersion"] == version


def test_unknown_protocol_offers_current_supported_version() -> None:
    replies = run_messages(FakeService(), initialization(version="unknown"))
    assert replies[0]["result"]["protocolVersion"] == "2025-11-25"


@pytest.mark.parametrize(
    ("name", "arguments", "action", "task_id"),
    [
        ("route", {"task": "plan", "agent": "local"}, "route", None),
        ("delegate", {"task": "work", "readonly": True}, "delegate", None),
        ("status", {}, "status", None),
        ("status", {"id": "a"}, "status", "a"),
        ("brief", {"id": "a"}, "brief", "a"),
        ("merge", {"id": "a"}, "merge", "a"),
        ("stats", {"since": "24h"}, "stats", None),
    ],
)
def test_each_tool_maps_only_to_frozen_request(
    name: str, arguments: dict[str, object], action: str, task_id: str | None
) -> None:
    service = FakeService()
    replies = run_messages(service, [*initialization(), call(name, arguments)])
    assert len(service.calls) == 1
    assert service.calls[0].action == action
    assert service.calls[0].task_id == task_id
    assert replies[-1]["result"]["isError"] is False
    assert replies[-1]["result"]["structuredContent"]["ok"] is True


@pytest.mark.parametrize(
    "field", ["approved", "yes", "verify", "max_usd", "repo", "channel", "task_id"]
)
def test_authority_bearing_and_extra_fields_never_reach_service(field: str) -> None:
    service = FakeService()
    replies = run_messages(
        service, [*initialization(), call(arguments={"task": "work", field: True})]
    )
    assert service.calls == []
    assert replies[-1]["error"]["code"] == -32602


@pytest.mark.parametrize(
    "arguments",
    [
        {"task": 1},
        {"task": ""},
        {"task": "   "},
        {"task": "work", "readonly": "true"},
        {"task": "work", "readonly": 1},
        {"task": "work", "agent": "unknown"},
        {"task": "x" * 8193},
    ],
)
def test_malformed_tool_types_are_not_coerced(arguments: dict[str, object]) -> None:
    service = FakeService()
    replies = run_messages(service, [*initialization(), call(arguments=arguments)])
    assert service.calls == []
    assert replies[-1]["error"]["code"] == -32602


def test_tools_cannot_run_before_initialized_notification() -> None:
    service = FakeService()
    replies = run_messages(service, [initialization()[0], call()])
    assert service.calls == []
    assert replies[-1]["error"]["code"] == -32002


def test_ping_is_allowed_before_initialize() -> None:
    replies = run_messages(FakeService(), [{"jsonrpc": "2.0", "id": 1, "method": "ping"}])
    assert replies == [{"jsonrpc": "2.0", "id": 1, "result": {}}]


@pytest.mark.parametrize("request_id", [True, None, [], "x" * 129])
def test_invalid_request_ids_do_not_dispatch(request_id: object) -> None:
    service = FakeService()
    replies = run_messages(service, [*initialization(), call(request_id=request_id)])
    assert service.calls == []
    assert replies[-1]["error"]["code"] == -32600


def test_unknown_method_and_tool_have_protocol_errors() -> None:
    replies = run_messages(
        FakeService(),
        [*initialization(), {"jsonrpc": "2.0", "id": 4, "method": "unknown"}, call("unknown", {})],
    )
    assert replies[-2]["error"]["code"] == -32601
    assert replies[-1]["error"]["code"] == -32602


def test_runtime_error_never_echoes_private_exception_input() -> None:
    service = FakeService()
    service.failure = ValueError("PRIVATE-RAW-PROMPT")
    replies = run_messages(service, [*initialization(), call()])
    assert replies[-1]["result"]["isError"] is True
    assert "PRIVATE-RAW-PROMPT" not in json.dumps(replies)


def test_runtime_os_error_is_a_tool_error_instead_of_silent_disconnect() -> None:
    service = FakeService()
    service.failure = OSError("PRIVATE-FILE-NAME")
    replies = run_messages(service, [*initialization(), call()])
    assert replies[-1]["result"]["isError"] is True
    assert "PRIVATE-FILE-NAME" not in json.dumps(replies)


def test_tool_result_secret_redaction_and_terminal_controls() -> None:
    token = "sk-" + "a" * 24
    service = FakeService(
        response=SurfaceResponse(
            ok=True,
            task=TaskView(task_id="a", status=TaskStatus.PASSED, summary=token + "\x1b[31m"),
        )
    )
    replies = run_messages(service, [*initialization(), call()])
    text = replies[-1]["result"]["structuredContent"]["task"]["summary"]
    assert token not in text
    assert "[REDACTED]" in text
    assert "\x1b" not in text


def test_progress_is_sent_only_with_current_progress_token() -> None:
    service = FakeService()
    tool = call()
    tool["params"]["_meta"] = {"progressToken": "token"}  # type: ignore[index]
    replies = run_messages(service, [*initialization(), tool])
    notice = next(reply for reply in replies if reply.get("method") == "notifications/progress")
    assert notice["params"]["progressToken"] == "token"
    assert notice["params"]["progress"] == 1
    assert all(
        "method" not in reply for reply in run_messages(FakeService(), [*initialization(), call()])
    )


@pytest.mark.parametrize(
    "text", ['{"secret":"PRIVATE"', '{"a":1,"a":2}\n', '{"x":NaN}\n', '{"x":"\\ud800"}\n', "null\n"]
)
def test_invalid_json_never_echoes_raw_input(text: str) -> None:
    output = io.StringIO()
    service = FakeService()
    serve_stdio(service, input=io.StringIO(text), output=output, errors=io.StringIO())
    assert "PRIVATE" not in output.getvalue()
    assert service.calls == []
    assert all("error" in json.loads(line) for line in output.getvalue().splitlines())


def test_input_size_bound_is_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_io, "MAX_MESSAGE_BYTES", 100)
    output = io.StringIO()
    serve_stdio(
        FakeService(),
        input=io.StringIO('"' + "x" * 200 + '"\n'),
        output=output,
        errors=io.StringIO(),
    )
    assert "exceeds input budget" in output.getvalue()


def test_oversized_response_is_a_bounded_tool_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_io, "MAX_OUTPUT_BYTES", 4096)
    response = SurfaceResponse(
        ok=True, tasks=[TaskView(task_id="x" * 10000, status=TaskStatus.PASSED)]
    )
    replies = run_messages(FakeService(response=response), [*initialization(), call()])
    assert replies[-1]["result"]["isError"] is True
    assert all(len(json.dumps(reply)) < 4096 for reply in replies)
