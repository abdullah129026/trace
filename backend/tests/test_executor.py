"""Tests for the bounded execution queue (Trace v2 item 3).

Contract under test: a burst past pool + queue is rejected with the
busy error, accepted runs complete correctly, and no run is left
carrying a slot once it finishes.
"""

import threading
import time

import pytest
from fastapi.testclient import TestClient

from app import main, rate_limit
from app.executor import BoundedExecutor, ExecutionBusy
from app.trace_schema import Trace, TraceResult


def _slow_trace(source, language, room_id="LOCAL", **kwargs):
    time.sleep(1.5)
    return Trace(
        language=language,
        room_id=room_id,
        source_lines=source.splitlines(),
        steps=[],
        result=TraceResult(status="ok", steps_captured=0),
    )


def test_queue_rejects_overflow_with_busy_error():
    queue = BoundedExecutor(max_workers=1, max_queued=1)
    started = threading.Event()
    release = threading.Event()

    def _block():
        started.set()
        release.wait(5)
        return "done"

    try:
        first = queue.submit(_block)
        assert started.wait(5)
        second = queue.submit(_block)  # queued behind the running one
        with pytest.raises(ExecutionBusy):
            queue.submit(_block)
        assert queue.in_flight == 2
        release.set()
        assert first.result(5) == "done"
        assert second.result(5) == "done"
        assert queue.in_flight == 0
    finally:
        release.set()
        queue.shutdown()


def test_execute_returns_busy_when_queue_full(monkeypatch):
    # One worker, one queue slot: of three simultaneous runs, two are
    # accepted and the third gets the busy error, in the standard shape.
    small = BoundedExecutor(max_workers=1, max_queued=1)
    monkeypatch.setattr(main, "execution_queue", small)
    monkeypatch.setattr(main, "run_trace", _slow_trace)
    rate_limit.reset_rate_limiter()
    results = []

    def _post():
        client = TestClient(main.app)
        results.append(
            client.post(
                "/execute",
                json={"source": "x = 1\n", "language": "python", "room_id": "ABCDEF"},
            )
        )

    threads = [threading.Thread(target=_post) for _ in range(3)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        assert sorted(r.status_code for r in results) == [200, 200, 503]
        busy = [r for r in results if r.status_code == 503][0]
        assert busy.json()["error"]["code"] == "execution_busy"
        assert busy.json()["error"]["message"]
        assert small.in_flight == 0
    finally:
        small.shutdown(wait=False)
        rate_limit.reset_rate_limiter()
