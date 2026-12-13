"""Request cancellation reaches native process, verification and local-client admission."""

import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

from agentstack.adapters._common import run_process
from agentstack.cancellation import CancelToken, RequestCancelledError, cancellation_scope
from agentstack.director.verify import CommandVerifier
from agentstack.llm.local_client import CancelledError, FifoGate, LocalClient


def test_cancelled_request_refuses_new_local_http_call() -> None:
    def forbidden(request: httpx.Request) -> httpx.Response:
        pytest.fail("cancelled request sent HTTP")

    client = LocalClient(
        "http://fake/v1", "fake", lambda effort: {}, transport=httpx.MockTransport(forbidden)
    )
    token = CancelToken()
    try:
        with cancellation_scope(token):
            token.cancel()
            with pytest.raises(CancelledError):
                client.chat([{"role": "user", "content": "work"}], effort="off")
    finally:
        client.close()


def test_cancellation_scope_is_per_call_and_restores_prior_context() -> None:
    from agentstack.cancellation import check_cancelled

    token = CancelToken()
    with cancellation_scope(token):
        token.cancel()
        with pytest.raises(RequestCancelledError):
            check_cancelled()
    check_cancelled()


def test_request_cancellation_wakes_a_shared_fifo_waiter() -> None:
    gate = FifoGate(1)
    gate.acquire(1)
    token = CancelToken()
    timer = threading.Timer(0.05, token.cancel)
    try:
        with cancellation_scope(token):
            timer.start()
            with pytest.raises(CancelledError):
                gate.acquire(2)
    finally:
        timer.join()
        gate.release()
    gate.acquire(0.1)
    gate.release()


def test_native_process_cancel_uses_existing_group_cleanup(tmp_path: Path) -> None:
    token = CancelToken()
    timer = threading.Timer(0.08, token.cancel)
    started = time.monotonic()
    with cancellation_scope(token):
        timer.start()
        try:
            with pytest.raises(RequestCancelledError):
                run_process(
                    [sys.executable, "-c", "import time; time.sleep(10)"], tmp_path, 10, grace_s=0.1
                )
        finally:
            timer.join()
    assert time.monotonic() - started < 2


def test_verify_cancel_uses_existing_group_cleanup(tmp_path: Path) -> None:
    token = CancelToken()
    timer = threading.Timer(0.08, token.cancel)
    started = time.monotonic()
    with cancellation_scope(token):
        timer.start()
        try:
            with pytest.raises(RequestCancelledError):
                CommandVerifier(tmp_path / "runs", grace_s=0.1).run(tmp_path, "sleep 10", 10)
        finally:
            timer.join()
    assert time.monotonic() - started < 2
