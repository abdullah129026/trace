"""Tests for the bounded execution queue (Trace v2 item 3).

Contract under test: a burst past pool + queue is rejected with the
busy error, accepted runs complete correctly, and no run is left
carrying a slot once it finishes. The real-sandbox burst below proves
the same contract against actual subprocess runs, not a faked slow
trace, and that no sandbox child is left behind afterwards.
"""

import os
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


# Real-sandbox burst programs: one statement of genuine work each, so
# every run takes a second or two inside the sandbox while recording
# only a couple of steps. The expected totals pin the trace output as
# correct, not just present.
_PY_SOURCE = "total = sum(range(60000000))\n"
_PY_TOTAL = 1799999970000000
_JS_SOURCE = "let total = Array.from({length: 2000000}, (_, i) => i).reduce((a, b) => a + b, 0);\n"
_JS_TOTAL = 1999999000000


def _sandbox_child_pids() -> set[int]:
    """Pids of live sandbox driver processes (python or node).

    Matched on whole argv tokens, not substrings: a shell running the
    test command can carry the words sandbox_driver or tracer.js in its
    own command line without being a sandbox child.
    """
    found = set()
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/cmdline", "rb") as handle:
                tokens = handle.read().split(b"\0")
        except OSError:
            continue
        if b"app.sandbox_driver" in tokens or any(
            token.endswith(b"/tracer.js") for token in tokens
        ):
            found.add(int(entry))
    return found


def _zombie_child_pids() -> list[int]:
    """Children of this process left unreaped (state Z)."""
    me = os.getpid()
    zombies = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat", "rb") as handle:
                data = handle.read()
        except OSError:
            continue
        rparen = data.rfind(b")")
        fields = data[rparen + 2 :].split()
        if len(fields) >= 2 and fields[0] == b"Z" and int(fields[1]) == me:
            zombies.append(int(entry))
    return zombies


def test_real_sandbox_burst_completes_accepted_and_leaves_no_orphans():
    # The real default queue: 2 workers + 4 queued. Eight simultaneous
    # real runs through /execute: six are accepted, two get the busy
    # error, and once everything drains no sandbox child is left.
    assert main.execution_queue.in_flight == 0
    assert not _sandbox_child_pids()
    rate_limit.reset_rate_limiter()
    jobs = [("python", _PY_SOURCE, _PY_TOTAL)] * 4 + [
        ("javascript", _JS_SOURCE, _JS_TOTAL)
    ] * 4
    results = []
    # All eight threads post at once: without the barrier, a slow thread
    # start could land after the first fast run finished and freed a slot.
    start = threading.Barrier(len(jobs))

    def _post(language, source):
        start.wait(10)
        client = TestClient(main.app)
        results.append(
            (
                language,
                client.post(
                    "/execute",
                    json={"source": source, "language": language, "room_id": "ABCDEF"},
                ),
            )
        )

    threads = [
        threading.Thread(target=_post, args=(language, source))
        for language, source, _expected in jobs
    ]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        assert all(not thread.is_alive() for thread in threads)
        assert sorted(r.status_code for _language, r in results) == [200] * 6 + [503] * 2
        for language, response in results:
            if response.status_code == 503:
                assert response.json()["error"]["code"] == "execution_busy"
                continue
            trace = response.json()["trace"]
            assert trace["language"] == language
            assert trace["result"]["status"] == "ok"
            expected = _PY_TOTAL if language == "python" else _JS_TOTAL
            assert trace["steps"][-1]["locals"]["total"] == expected
        assert main.execution_queue.in_flight == 0
        assert not _sandbox_child_pids()
        assert not _zombie_child_pids()
    finally:
        rate_limit.reset_rate_limiter()
