"""Tests for run and room observability (Trace v2 item 9, slice 1).

Contract under test: scripted runs move the since-boot counters exactly,
GET /status/observability matches them, and the one structured log
record per run carries counts and enums only, never user code or
variable values.
"""

import json
import logging
from concurrent.futures import Future

import pytest
from fastapi.testclient import TestClient

from app import main, observability, rate_limit, room_events, rooms
from app.executor import ExecutionBusy
from app.sandbox import SandboxError

client = TestClient(main.app)

GOOD_ROOM = "ABCDEF"
# Distinctive code and value: neither may ever appear in a log record.
SECRET = "DISTINCTIVE_SECRET_VALUE_9f3k"
SECRET_SRC = f"marker_variable = '{SECRET}'\nprint(marker_variable)\n"


@pytest.fixture(autouse=True)
def _clean_state():
    observability.reset()
    rate_limit.reset_rate_limiter()
    rooms.reset()
    room_events.reset()
    yield
    observability.reset()
    rate_limit.reset_rate_limiter()
    rooms.reset()
    room_events.reset()


def execute(source=SECRET_SRC, language="python"):
    return client.post(
        "/execute",
        json={"source": source, "language": language, "room_id": GOOD_ROOM},
    )


def status():
    resp = client.get("/status/observability")
    assert resp.status_code == 200
    return resp.json()


def run_records(caplog):
    return [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.name == "trace.observability"
        and json.loads(record.getMessage())["event"] == "run"
    ]


def test_scripted_runs_move_counters_exactly_and_endpoint_matches(caplog):
    with caplog.at_level(logging.INFO, logger="trace.observability"):
        ok = execute()
        assert ok.status_code == 200
        ok_steps = ok.json()["trace"]["result"]["steps_captured"]
        assert ok_steps > 0

        err = execute(source=f"x = '{SECRET}'\ny = 1 / 0\n")
        assert err.status_code == 200
        assert err.json()["trace"]["result"]["status"] == "error"
        err_steps = err.json()["trace"]["result"]["steps_captured"]

    snap = status()
    assert snap["runs"] == {
        "total": 2, "ok": 1, "error": 1, "truncated": 0,
        "busy": 0, "sandbox_failure": 0,
    }
    assert snap["runs_by_language"] == {"python": 2}
    assert snap["steps_captured"] == ok_steps + err_steps
    assert snap["truncated_runs"] == 0
    assert snap["kill_reasons"] == {"timeout": 0, "signal": 0, "output_cap": 0}
    assert snap["queue_wait_ms"]["count"] == 2
    assert snap["duration_ms"]["count"] == 2
    assert snap["duration_ms"]["total"] >= snap["duration_ms"]["max"] > 0
    assert snap["uptime_seconds"] >= 0
    # The endpoint is the snapshot, not a second source of truth.
    assert {k: v for k, v in snap.items() if k != "uptime_seconds"} == {
        k: v for k, v in observability.snapshot().items()
        if k != "uptime_seconds"
    }

    records = run_records(caplog)
    assert [r["status"] for r in records] == ["ok", "error"]
    assert records[0]["steps_captured"] == ok_steps
    assert records[0]["truncated"] is False
    assert records[0]["kill_reason"] is None
    assert records[0]["duration_ms"] > 0
    assert records[0]["queue_wait_ms"] >= 0
    # No code, no variable values, no room code in any log record.
    assert SECRET not in caplog.text
    assert "marker_variable" not in caplog.text
    assert GOOD_ROOM not in caplog.text


def test_truncated_run_is_counted(caplog):
    with caplog.at_level(logging.INFO, logger="trace.observability"):
        resp = execute(source="total = 0\nfor i in range(5000):\n    total += i\n")
    assert resp.status_code == 200
    result = resp.json()["trace"]["result"]
    assert result["status"] == "truncated"
    assert result["truncated"] is True

    snap = status()
    assert snap["runs"]["total"] == 1
    assert snap["runs"]["truncated"] == 1
    assert snap["truncated_runs"] == 1
    assert snap["steps_captured"] == result["steps_captured"]

    (record,) = run_records(caplog)
    assert record["status"] == "truncated"
    assert record["truncated"] is True


def test_busy_rejection_is_counted_and_logged_without_code(monkeypatch, caplog):
    class _FullQueue:
        def submit(self, fn):
            raise ExecutionBusy("full")

    monkeypatch.setattr(main, "execution_queue", _FullQueue())
    with caplog.at_level(logging.INFO, logger="trace.observability"):
        resp = execute()
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "execution_busy"

    snap = status()
    assert snap["runs"] == {
        "total": 1, "ok": 0, "error": 0, "truncated": 0,
        "busy": 1, "sandbox_failure": 0,
    }
    # A rejected run never reached a worker: no timing aggregates.
    assert snap["queue_wait_ms"]["count"] == 0
    assert snap["duration_ms"]["count"] == 0

    (record,) = run_records(caplog)
    assert record["status"] == "busy"
    assert record["duration_ms"] is None
    assert SECRET not in caplog.text


def test_sandbox_failure_is_counted_and_error_text_not_logged(monkeypatch, caplog):
    class _FailingQueue:
        def submit(self, fn):
            future = Future()
            future.set_exception(SandboxError(f"driver quoted {SECRET}"))
            return future

    monkeypatch.setattr(main, "execution_queue", _FailingQueue())
    with caplog.at_level(logging.INFO, logger="trace.observability"):
        resp = execute()
    assert resp.status_code == 500
    assert resp.json()["error"]["code"] == "sandbox_failure"

    snap = status()
    assert snap["runs"]["total"] == 1
    assert snap["runs"]["sandbox_failure"] == 1

    (record,) = run_records(caplog)
    assert record["status"] == "sandbox_failure"
    assert SECRET not in caplog.text


def test_kill_reason_classification_drops_the_message():
    classify = observability.classify_kill_reason
    assert classify("execution timed out after 10 seconds (wall clock)") == "timeout"
    assert classify("execution killed by SIGXCPU: sandbox resource limit exceeded") == "signal"
    assert classify("trace output exceeded 2097152 byte cap") == "output_cap"
    # User errors can embed values; they classify to None and are dropped.
    assert classify(f"ValueError: {SECRET}") is None
    assert classify("ZeroDivisionError: division by zero") is None
    assert classify(None) is None


def test_room_lifecycle_counters(caplog):
    with caplog.at_level(logging.INFO, logger="trace.observability"):
        code = client.post("/rooms").json()["code"]
        with client.websocket_connect(f"/rooms/{code}/events") as ws:
            assert ws.receive_json()["type"] == "hello"

    snap = status()
    assert snap["rooms"] == {"created": 1, "joins": 1, "leaves": 1, "evicted": 0}
    # The room code is the room's only credential; it is never logged.
    assert code not in caplog.text
    events = [
        json.loads(record.getMessage())["event"]
        for record in caplog.records
        if record.name == "trace.observability"
    ]
    assert events == ["room_created", "room_join", "room_leave"]


def test_status_starts_at_zero_and_carries_no_user_data():
    snap = status()
    assert snap["runs"]["total"] == 0
    assert snap["rooms"] == {"created": 0, "joins": 0, "leaves": 0, "evicted": 0}
    assert snap["steps_captured"] == 0


def test_room_evictions_are_counted_without_logging_codes(caplog, monkeypatch):
    monkeypatch.setattr(rooms, "ROOM_STORE_CAP", 2)
    with caplog.at_level(logging.INFO, logger="trace.observability"):
        codes = [rooms.create().code for _ in range(4)]
    snap = status()
    assert snap["rooms"]["evicted"] == 2
    assert rooms.get(codes[0]) is None and rooms.get(codes[1]) is None
    assert rooms.get(codes[3]) is not None
    evicted = [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.name == "trace.observability"
        and json.loads(record.getMessage())["event"] == "room_evicted"
    ]
    assert len(evicted) == 2
    for code in codes:
        assert code not in caplog.text
