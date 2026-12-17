"""Run and room observability (Trace v2 item 9, slice 1).

Aggregate counters since boot plus one structured (JSON) log record per
run and per room lifecycle event. Aggregates and enums only: user code,
variable values, stdout, error messages and room codes are NEVER logged
or counted here, because an exception message or a room code can carry
exactly the data this module must not leak. Kill reasons are classified
into a fixed enum from the sandbox's own message prefixes; the message
itself is dropped.
"""

from __future__ import annotations

import json
import logging
import threading
import time

log = logging.getLogger("trace.observability")

_lock = threading.Lock()
_booted_at = time.monotonic()

# Run outcomes: ok / error / truncated come from TraceResult.status;
# busy (queue full) and sandbox_failure never produce a trace.
_RUN_OUTCOMES = ("ok", "error", "truncated", "busy", "sandbox_failure")
_KILL_REASONS = ("timeout", "signal", "output_cap")


def _fresh() -> dict:
    return {
        "runs": {outcome: 0 for outcome in _RUN_OUTCOMES},
        "runs_by_language": {},
        "steps_captured": 0,
        "truncated_runs": 0,
        "kill_reasons": {reason: 0 for reason in _KILL_REASONS},
        # Millisecond aggregates over runs that reached a worker
        # (busy rejections have neither a queue wait nor a duration).
        "queue_wait_ms": {"count": 0, "total": 0.0, "max": 0.0},
        "duration_ms": {"count": 0, "total": 0.0, "max": 0.0},
        "rooms": {"created": 0, "joins": 0, "leaves": 0, "evicted": 0},
    }


_counters = _fresh()


def classify_kill_reason(error: str | None) -> str | None:
    """Map a sandbox kill message to its enum; user errors return None.

    Only the sandbox's own fixed prefixes match (see sandbox.py), so a
    user exception message is never echoed into a log or a counter name.
    """
    if not error:
        return None
    if error.startswith("execution timed out"):
        return "timeout"
    if error.startswith("execution killed by"):
        return "signal"
    if error.startswith("trace output exceeded"):
        return "output_cap"
    return None


def _add_timing(aggregate: dict, value_ms: float) -> None:
    aggregate["count"] += 1
    aggregate["total"] += value_ms
    aggregate["max"] = max(aggregate["max"], value_ms)


def record_run(
    *,
    language: str,
    status: str,
    steps_captured: int = 0,
    truncated: bool = False,
    queue_wait_ms: float | None = None,
    duration_ms: float | None = None,
    kill_reason: str | None = None,
) -> None:
    """Count one run outcome and emit its single structured log record."""
    if status not in _RUN_OUTCOMES:
        raise ValueError(f"unknown run status: {status!r}")
    if kill_reason is not None and kill_reason not in _KILL_REASONS:
        raise ValueError(f"unknown kill reason: {kill_reason!r}")
    with _lock:
        _counters["runs"][status] += 1
        by_language = _counters["runs_by_language"]
        by_language[language] = by_language.get(language, 0) + 1
        _counters["steps_captured"] += steps_captured
        if truncated:
            _counters["truncated_runs"] += 1
        if kill_reason is not None:
            _counters["kill_reasons"][kill_reason] += 1
        if queue_wait_ms is not None:
            _add_timing(_counters["queue_wait_ms"], queue_wait_ms)
        if duration_ms is not None:
            _add_timing(_counters["duration_ms"], duration_ms)
    log.info(
        "%s",
        json.dumps(
            {
                "event": "run",
                "language": language,
                "status": status,
                "steps_captured": steps_captured,
                "truncated": truncated,
                "queue_wait_ms": None if queue_wait_ms is None else round(queue_wait_ms, 3),
                "duration_ms": None if duration_ms is None else round(duration_ms, 3),
                "kill_reason": kill_reason,
            },
            sort_keys=True,
        ),
    )


def record_room_event(event: str, members: int | None = None) -> None:
    """Count one room lifecycle event (created/join/leave/evicted).

    No room code: the code is the room's only credential.
    """
    key = {"created": "created", "join": "joins", "leave": "leaves",
           "evicted": "evicted"}.get(event)
    if key is None:
        raise ValueError(f"unknown room event: {event!r}")
    with _lock:
        _counters["rooms"][key] += 1
    record = {"event": f"room_{event}"}
    if members is not None:
        record["members"] = members
    log.info("%s", json.dumps(record, sort_keys=True))


def _timing_snapshot(aggregate: dict) -> dict:
    count = aggregate["count"]
    return {
        "count": count,
        "total": round(aggregate["total"], 3),
        "max": round(aggregate["max"], 3),
        "avg": round(aggregate["total"] / count, 3) if count else 0.0,
    }


def snapshot() -> dict:
    """Aggregate counts since boot; safe to serve as-is (no user data)."""
    with _lock:
        counters = json.loads(json.dumps(_counters))  # deep copy under lock
    runs = counters["runs"]
    return {
        "uptime_seconds": round(time.monotonic() - _booted_at, 3),
        "runs": {"total": sum(runs.values()), **runs},
        "runs_by_language": counters["runs_by_language"],
        "steps_captured": counters["steps_captured"],
        "truncated_runs": counters["truncated_runs"],
        "kill_reasons": counters["kill_reasons"],
        "queue_wait_ms": _timing_snapshot(counters["queue_wait_ms"]),
        "duration_ms": _timing_snapshot(counters["duration_ms"]),
        "rooms": counters["rooms"],
    }


def reset() -> None:
    """Test helper: zero the counters and restart the boot clock."""
    global _counters, _booted_at
    with _lock:
        _counters = _fresh()
        _booted_at = time.monotonic()
