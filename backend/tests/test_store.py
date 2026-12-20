"""Contract tests for the TraceStore interface (v2 item 1, slice 1).

These run against the in-memory backend today; the Neon Postgres backend
(slice 2) must satisfy the same save/load/expiry/eviction contract, so
the assertions name interface behavior, not in-memory internals.
"""

from app import store
from app.store import InMemoryTraceStore
from app.trace_schema import Trace, TraceResult


def make_trace(room_id="LOCAL"):
    return Trace(
        language="python",
        room_id=room_id,
        source_lines=["x = 1"],
        steps=[],
        result=TraceResult(status="ok", steps_captured=0),
    )


class FakeClock:
    def __init__(self):
        self.now = 1_000.0

    def __call__(self):
        return self.now


def test_save_then_load_round_trips():
    traces = InMemoryTraceStore()
    trace = make_trace()
    trace_id = traces.save(trace)
    assert traces.load(trace_id) == trace


def test_save_returns_unique_ids():
    traces = InMemoryTraceStore()
    ids = {traces.save(make_trace()) for _ in range(20)}
    assert len(ids) == 20


def test_load_unknown_id_returns_none():
    assert InMemoryTraceStore().load("no-such-id") is None


def test_trace_expires_after_ttl():
    clock = FakeClock()
    traces = InMemoryTraceStore(ttl_seconds=100, clock=clock)
    trace_id = traces.save(make_trace())
    clock.now += 99
    assert traces.load(trace_id) is not None
    clock.now += 1
    assert traces.load(trace_id) is None


def test_eviction_drops_oldest_past_cap():
    traces = InMemoryTraceStore(cap=3)
    ids = [traces.save(make_trace()) for _ in range(4)]
    assert traces.load(ids[0]) is None
    assert all(traces.load(trace_id) is not None for trace_id in ids[1:])


def test_expired_entries_purge_before_live_eviction():
    clock = FakeClock()
    traces = InMemoryTraceStore(cap=2, ttl_seconds=100, clock=clock)
    stale_id = traces.save(make_trace())
    clock.now += 50
    live_id = traces.save(make_trace())
    clock.now += 60  # stale is expired, live has 40s left
    traces.save(make_trace())
    assert traces.load(stale_id) is None
    assert traces.load(live_id) is not None


def test_reset_empties_store():
    traces = InMemoryTraceStore()
    trace_id = traces.save(make_trace())
    traces.reset()
    assert traces.load(trace_id) is None


def test_module_level_functions_keep_route_contract():
    store.reset_store()
    try:
        trace = make_trace()
        trace_id = store.save_trace(trace)
        assert store.load_trace(trace_id) == trace
        assert store.load_trace("no-such-id") is None
    finally:
        store.reset_store()
