"""Bounded verification capture with whole-line and multiline-key redaction."""

import re
import threading
from collections import deque
from pathlib import Path
from typing import IO

from agentstack.adapters._common import redact

MAX_LOG_BYTES = 20 * 1024 * 1024
TAIL_LINES = 200
TAIL_CHARS = 65536
_READ_LIMIT = 65536
_KEY = re.compile(rb"-----(BEGIN|END) [A-Z0-9 ]{0,128}PRIVATE KEY(?: BLOCK)?-----")


class OutputCapture(threading.Thread):
    """Drain output continuously; redact complete bounded lines before writing any bytes.

    Oversize lines are omitted entirely, so a token split at a read boundary cannot leak.
    Private-key blocks stay redacted across physical lines and fragments, including EOF.
    """

    def __init__(self, stream: IO[bytes], log_path: Path) -> None:
        super().__init__(daemon=True)
        self._stream = stream
        self._log_path = log_path
        self._tail: deque[str] = deque(maxlen=TAIL_LINES)
        self.truncated = False

    def run(self) -> None:
        """Read until EOF while keeping memory and output bounded."""
        written = 0
        pending = bytearray()
        scan_tail = b""
        private = sensitive = oversized = False
        with self._log_path.open("w", encoding="utf-8") as log:

            def emit() -> None:
                nonlocal written, pending, sensitive, oversized, scan_tail
                if sensitive:
                    line = "[REDACTED PRIVATE KEY]\n"
                elif oversized:
                    line = "[output line omitted: safe capture limit exceeded]\n"
                    self.truncated = True
                else:
                    line = redact(pending.decode("utf-8", errors="replace"))
                self._tail.append(line)
                size = len(line.encode("utf-8"))
                if written + size <= MAX_LOG_BYTES:
                    log.write(line)
                    written += size
                else:
                    self.truncated = True
                pending.clear()
                sensitive, oversized, scan_tail = private, False, b""

            for raw in iter(lambda: self._stream.readline(_READ_LIMIT), b""):
                scan = scan_tail + raw
                for match in _KEY.finditer(scan):
                    sensitive = True
                    private = match[1] == b"BEGIN"
                scan_tail = scan[-256:]
                if not oversized:
                    pending.extend(raw)
                    if len(pending) > _READ_LIMIT:
                        oversized = True
                        pending.clear()
                if raw.endswith(b"\n"):
                    emit()
            if pending or oversized or sensitive:
                emit()

    def tail(self) -> str:
        """Return the last 200 lines (at most 64 KiB characters) of the redacted output."""
        lines = "".join(self._tail).splitlines(keepends=True)[-TAIL_LINES:]
        return "".join(lines)[-TAIL_CHARS:]
