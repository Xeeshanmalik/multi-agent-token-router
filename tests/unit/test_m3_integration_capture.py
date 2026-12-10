"""Review reproductions for safe capture across read and private-key boundaries."""

from io import BytesIO
from pathlib import Path

import pytest

from agentstack.director.verify_output import OutputCapture


@pytest.mark.parametrize("prefix", [0, 65533, 65535])
def test_token_crossing_read_boundary_never_reaches_log_or_tail(
    tmp_path: Path, prefix: int
) -> None:
    token = "sk-" + "a" * 24
    text = "x" * prefix + " " + token + "\n"
    capture = OutputCapture(BytesIO(text.encode()), tmp_path / "output.log")
    capture.run()
    assert token not in (tmp_path / "output.log").read_text()
    assert token not in capture.tail()


@pytest.mark.parametrize("footer", ["", "-----END PRIVATE KEY-----\n"])
def test_multiline_and_unterminated_private_keys_are_redacted(tmp_path: Path, footer: str) -> None:
    content = "synthetic-private-key-body"
    text = "-----BEGIN PRIVATE KEY-----\n" + content + "\n" + footer
    capture = OutputCapture(BytesIO(text.encode()), tmp_path / "output.log")
    capture.run()
    assert content not in (tmp_path / "output.log").read_text()
    assert content not in capture.tail()
