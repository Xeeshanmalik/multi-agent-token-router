"""A fake OpenAI-compatible server for tests: real HTTP on 127.0.0.1, scripted behavior.

Usage: `with FakeOpenAIServer() as server: client = LocalClient(server.endpoint, ...)`.
It records every chat request in `server.requests`, streams SSE chunks with a final usage chunk,
and can fail with scripted HTTP statuses, delay chunks, or make one `reasoning_effort` mapping
effective (`effective_mapping`) so mapping probes can be tested.
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Any, Self

THINKING_TOKENS = 200
ANSWER_TOKENS = 5


class FakeOpenAIServer:
    """Scriptable `/v1/models` and `/v1/chat/completions` server on an ephemeral port."""

    def __init__(
        self,
        model: str = "fake-model",
        reply: str = "ok",
        json_reply: str = '{"answer": "ok"}',
        effective_mapping: str = "top_level",
    ) -> None:
        self.model = model
        self.reply = reply
        self.json_reply = json_reply
        self.effective_mapping = effective_mapping  # "top_level" or "template_kwargs"
        self.fail_statuses: list[int] = []
        self.chunk_delay_s = 0.0
        self.first_byte_delay_s = 0.0  # a silent server: no response for this long
        self.requests: list[dict[str, Any]] = []
        self.active = 0
        self.max_active = 0
        self._lock = threading.Lock()
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def endpoint(self) -> str:
        """The OpenAI base URL, e.g. `http://127.0.0.1:54321/v1`."""
        return f"http://127.0.0.1:{self._httpd.server_port}/v1"

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def _effort(self, body: dict[str, Any]) -> str | None:
        if self.effective_mapping == "top_level":
            return body.get("reasoning_effort")
        kwargs = body.get("chat_template_kwargs") or {}
        return kwargs.get("reasoning_effort")

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send_json(self, status: int, payload: dict[str, Any]) -> None:
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                if self.path == "/v1/models":
                    self._send_json(200, {"data": [{"id": outer.model, "object": "model"}]})
                else:
                    self._send_json(404, {"error": "not found"})

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                with outer._lock:
                    outer.requests.append(body)
                    status = outer.fail_statuses.pop(0) if outer.fail_statuses else 200
                    outer.active += 1
                    outer.max_active = max(outer.max_active, outer.active)
                try:
                    time.sleep(outer.first_byte_delay_s)
                    if status != 200:
                        self._send_json(status, {"error": "scripted failure"})
                    else:
                        self._stream(body)
                finally:
                    with outer._lock:
                        outer.active -= 1

            def _stream(self, body: dict[str, Any]) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                structured = "response_format" in body
                text = outer.json_reply if structured else outer.reply
                thinking = 0 if outer._effort(body) in ("off", "none") else THINKING_TOKENS
                is_off = outer._effort(body) in ("off", "none")
                try:
                    if not is_off:
                        think = {"choices": [{"delta": {"reasoning": "thinking about it"}}]}
                        self.wfile.write(f"data: {json.dumps(think)}\n\n".encode())
                    for word in text.split(" "):
                        chunk = {"choices": [{"delta": {"content": word + " "}}]}
                        self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                        self.wfile.flush()
                        time.sleep(outer.chunk_delay_s)
                    usage = {
                        "prompt_tokens": 10,
                        "completion_tokens": ANSWER_TOKENS + thinking,
                    }
                    final = {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": usage}
                    self.wfile.write(f"data: {json.dumps(final)}\n\ndata: [DONE]\n\n".encode())
                except (BrokenPipeError, ConnectionResetError):
                    return

        return Handler
