"""Sequential stdio MCP server over the injected, runtime-authorized surface facade."""

import secrets
import sys
import time
from typing import TextIO

from agentstack import __version__
from agentstack.cancellation import (
    CancelToken,
    RequestCancelledError,
    cancellation_scope,
    check_cancelled,
)
from agentstack.contracts import ApprovalRequest, SurfaceEvent, SurfaceResponse, SurfaceService
from agentstack.surfaces import mcp_io
from agentstack.surfaces.mcp_io import Connection, InputTimeoutError
from agentstack.surfaces.mcp_schema import PROTOCOLS, mapping, tool_request, tools_list
from agentstack.surfaces.shell_render import safe_text

Id = str | int


def _id(value: object) -> bool:
    return type(value) is int or (isinstance(value, str) and len(value) <= 128)


def _result(connection: Connection, request_id: object, value: object) -> None:
    connection.send({"jsonrpc": "2.0", "id": request_id, "result": value})


def _error(connection: Connection, request_id: object, code: int, text: str) -> None:
    connection.send({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": text}})


def _clean(value: object) -> object:
    if isinstance(value, str):
        return safe_text(value, mcp_io.MAX_OUTPUT_BYTES)
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items()}
    return value


class Session:
    """Negotiated protocol state and per-call human approval, without request-granted authority."""

    def __init__(self, connection: Connection, service: SurfaceService) -> None:
        self.connection, self.service = connection, service
        self.version: str | None = None
        self.ready = False
        self.form = False
        self.closed = False
        self.active_id: object = None
        self.progress_token: object = None
        self.progress_count = 0

    def _initialize(self, request_id: object, params: object) -> None:
        obj = mapping(params)
        if self.version is not None:
            _error(self.connection, request_id, -32600, "Already initialized")
            return
        if obj is None or not isinstance(obj.get("protocolVersion"), str):
            _error(self.connection, request_id, -32602, "Invalid initialization parameters")
            return
        capabilities = mapping(obj.get("capabilities"))
        client = mapping(obj.get("clientInfo"))
        if (
            capabilities is None
            or client is None
            or not isinstance(client.get("name"), str)
            or not isinstance(client.get("version"), str)
        ):
            _error(self.connection, request_id, -32602, "Invalid initialization parameters")
            return
        wanted = obj["protocolVersion"]
        self.version = wanted if isinstance(wanted, str) and wanted in PROTOCOLS else PROTOCOLS[0]
        elicitation = mapping(capabilities.get("elicitation"))
        self.form = (
            self.version != "2024-11-05"
            and elicitation is not None
            and (not elicitation or isinstance(elicitation.get("form"), dict))
        )
        _result(
            self.connection,
            request_id,
            {
                "protocolVersion": self.version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "agentstack", "version": __version__},
            },
        )

    def approval(self, request: ApprovalRequest) -> bool:
        """Ask a negotiated human form and accept only its current exact literal-true response."""
        check_cancelled()
        if not self.form or self.closed:
            return False
        approval_id = "agentstack-approval-" + secrets.token_hex(16)
        sent = time.monotonic()
        deadline = sent + mcp_io.APPROVAL_TIMEOUT_S
        self.connection.send(
            {
                "jsonrpc": "2.0",
                "id": approval_id,
                "method": "elicitation/create",
                "params": {
                    "message": safe_text(request.action, 2000)
                    + "\n"
                    + safe_text(request.cost, 1000),
                    "requestedSchema": {
                        "type": "object",
                        "properties": {
                            "approved": {
                                "type": "boolean",
                                "title": "Approve this action",
                                "default": False,
                            }
                        },
                        "required": ["approved"],
                        "additionalProperties": False,
                    },
                },
            }
        )
        while (remaining := deadline - time.monotonic()) > 0:
            check_cancelled()
            try:
                incoming = self.connection.receive(remaining)
            except InputTimeoutError:
                return False
            check_cancelled()
            if incoming.eof:
                self.closed = True
                return False
            if incoming.error is not None:
                return False
            message = mapping(incoming.value)
            if message is None or message.get("jsonrpc") != "2.0":
                return False
            if message.get("method") == "notifications/cancelled":
                params = mapping(message.get("params"))
                if params is not None and params.get("requestId") == self.active_id:
                    return False
                continue
            if "method" in message:
                # Sequential execution: never execute a second tool during a human prompt.
                if "id" in message and _id(message["id"]):
                    if message["method"] == "ping":
                        _result(self.connection, message["id"], {})
                    else:
                        _error(self.connection, message["id"], -32000, "Another request is active")
                continue
            if incoming.arrived < sent or message.get("id") != approval_id:
                continue
            result = mapping(message.get("result"))
            if "error" in message or result is None or result.get("action") != "accept":
                return False
            content = mapping(result.get("content"))
            return (
                content is not None and set(content) == {"approved"} and content["approved"] is True
            )
        return False

    def progress(self, event: SurfaceEvent) -> None:
        """Send progress only for the current client's declared progress token."""
        check_cancelled()
        if self.progress_token is None:
            return
        self.progress_count += 1
        self.connection.send(
            {
                "jsonrpc": "2.0",
                "method": "notifications/progress",
                "params": {
                    "progressToken": self.progress_token,
                    "progress": self.progress_count,
                    "message": safe_text(event.message, 1000),
                },
            }
        )

    def _call(self, request_id: object, params: object, arrived: float) -> None:
        obj = mapping(params)
        try:
            if obj is None or set(obj) - {"name", "arguments", "_meta"}:
                raise ValueError("invalid tool parameters")
            request = tool_request(obj.get("name"), obj.get("arguments", {}))
            meta = mapping(obj.get("_meta"))
            token = meta.get("progressToken") if meta else None
            if token is not None and not _id(token):
                raise ValueError("invalid progress token")
        except (ValueError, TypeError):
            _error(self.connection, request_id, -32602, "Invalid tool parameters")
            return
        self.active_id, self.progress_token, self.progress_count = request_id, token, 0
        cancellation = CancelToken()
        self.connection.activate(request_id, cancellation, arrived)
        try:
            with cancellation_scope(cancellation):
                check_cancelled()
                response = self.service.call(request, approve=self.approval, progress=self.progress)
                check_cancelled()
            checked = SurfaceResponse.model_validate_json(response.model_dump_json(warnings="none"))
            value = _clean(checked.model_dump(mode="json"))
            import json

            result: dict[str, object] = {
                "content": [
                    {"type": "text", "text": json.dumps(value, ensure_ascii=False, allow_nan=False)}
                ],
                "isError": not checked.ok,
            }
            if self.version != "2024-11-05":
                result["structuredContent"] = value
            if cancellation.is_set():
                raise RequestCancelledError("request cancelled")
            _result(self.connection, request_id, result)
        except RequestCancelledError:
            if self.connection.disconnected:
                self.closed = True
            else:
                _result(
                    self.connection,
                    request_id,
                    {
                        "content": [
                            {"type": "text", "text": "Request cancelled; task state retained."}
                        ],
                        "isError": True,
                    },
                )
        except BrokenPipeError:
            self.closed = True
        except Exception:
            # Validation/runtime exceptions may include private input. Emit only a fixed error.
            _result(
                self.connection,
                request_id,
                {
                    "content": [
                        {"type": "text", "text": "Request failed; inspect local task state."}
                    ],
                    "isError": True,
                },
            )
        finally:
            self.connection.deactivate(cancellation)
            self.active_id, self.progress_token = None, None

    def dispatch(self, value: object, *, arrived: float | None = None) -> None:
        """Handle one strict JSON-RPC request/notification; unsolicited responses grant nothing."""
        obj = mapping(value)
        if obj is None or obj.get("jsonrpc") != "2.0":
            _error(self.connection, None, -32600, "Invalid request")
            return
        if "method" not in obj:
            return  # stale/unsolicited responses cannot approve any future call
        method = obj["method"]
        if not isinstance(method, str):
            _error(self.connection, None, -32600, "Invalid request")
            return
        if "id" not in obj:
            if method == "notifications/initialized" and self.version is not None:
                self.ready = True
            return
        request_id = obj["id"]
        if not _id(request_id) or set(obj) - {"jsonrpc", "id", "method", "params"}:
            _error(self.connection, None, -32600, "Invalid request")
            return
        params = obj.get("params", {})
        if method == "initialize":
            self._initialize(request_id, params)
        elif method == "ping":
            _result(self.connection, request_id, {})
        elif not self.ready:
            _error(self.connection, request_id, -32002, "Server is not initialized")
        elif method == "tools/list":
            if mapping(params) is None or params:
                _error(self.connection, request_id, -32602, "Invalid listing parameters")
            else:
                _result(self.connection, request_id, {"tools": tools_list()})
        elif method == "tools/call":
            self._call(request_id, params, arrived if arrived is not None else time.monotonic())
        else:
            _error(self.connection, request_id, -32601, "Method not found")


def serve_stdio(
    service: SurfaceService,
    *,
    input: TextIO | None = None,
    output: TextIO | None = None,
    errors: TextIO | None = None,
) -> None:
    """Serve bounded MCP messages only on stdout, exiting cleanly on EOF or interruption."""
    source, destination, diagnostics = (
        input or sys.stdin,
        output or sys.stdout,
        errors or sys.stderr,
    )
    connection = Connection(source, destination)
    session = Session(connection, service)
    try:
        for _ in range(mcp_io.MAX_MESSAGES):
            incoming = connection.receive()
            if incoming.eof:
                return
            if incoming.error is not None:
                _error(connection, None, -32700, incoming.error)
            else:
                session.dispatch(incoming.value, arrived=incoming.arrived)
            if session.closed:
                return
    except (KeyboardInterrupt, EOFError, OSError, BrokenPipeError):
        return
    except Exception:
        diagnostics.write("MCP session stopped after a bounded protocol failure.\n")
        diagnostics.flush()
    finally:
        connection.close()
