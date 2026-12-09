"""Bounded, redacted capture of a verification command's output."""

import threading
from collections import deque
from pathlib import Path
from typing import IO

from agentstack.adapters._common import redact

MAX_LOG_BYTES = 20 * 1024 * 1024
TAIL_LINES = 200
TAIL_CHARS = 65536
_READ_LIMIT = 65536


class OutputCapture(threading.Thread):
    """Copies a process's merged output to a redacted log file and keeps a bounded tail.

    The file stops growing at `MAX_LOG_BYTES` but the stream is always drained, so the child
    never blocks on a full pipe. Memory use is bounded by the tail window.
    """

    def __init__(self, stream: IO[bytes], log_path: Path) -> None:
        super().__init__(daemon=True)
        self._stream = stream
        self._log_path = log_path
        self._tail: deque[str] = deque(maxlen=TAIL_LINES * 2)
        self.truncated = False

    def run(self) -> None:
        """Read until EOF."""
        written = 0
        with self._log_path.open("w", encoding="utf-8") as log:
            for raw in iter(lambda: self._stream.readline(_READ_LIMIT), b""):
                line = redact(raw.decode("utf-8", errors="replace"))
                self._tail.append(line)
                if written + len(line) <= MAX_LOG_BYTES:
                    log.write(line)
                    written += len(line)
                else:
                    self.truncated = True

    def tail(self) -> str:
        """Return the last 200 lines (at most 64 KiB characters) of the redacted output."""
        text = redact("".join(self._tail))
        lines = text.splitlines(keepends=True)[-TAIL_LINES:]
        return "".join(lines)[-TAIL_CHARS:]
