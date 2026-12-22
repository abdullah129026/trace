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


# --- Postgres backend (v2 item 1, slice 2) ---

import os

import pytest

from app.store import PostgresTraceStore, select_store


def test_select_store_without_database_url_is_in_memory():
    assert isinstance(select_store({}), InMemoryTraceStore)
    assert isinstance(select_store({"DATABASE_URL": "  "}), InMemoryTraceStore)


def test_select_store_with_database_url_is_postgres():
    # Construction must not connect: a configured-but-down database
    # fails on the first operation, not at import time.
    assert isinstance(
        select_store({"DATABASE_URL": "postgresql://unused"}),
        PostgresTraceStore,
    )


def test_postgres_unreachable_hard_fails_never_falls_back():
    def down():
        raise RuntimeError("connection refused")

    traces = PostgresTraceStore("postgresql://unused", connect=down)
    with pytest.raises(RuntimeError):
        traces.save(make_trace())
    with pytest.raises(RuntimeError):
        traces.load("any-id")


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query, params=None):
        self.conn.queries.append((" ".join(query.split()), params))

    def fetchone(self):
        return self.conn.row


class FakeConnection:
    def __init__(self, row=None):
        self.queries = []
        self.row = row

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self):
        return FakeCursor(self)


def test_postgres_save_purges_expired_and_inserts_with_ttl():
    conn = FakeConnection()
    traces = PostgresTraceStore(
        "postgresql://unused", ttl_seconds=100, connect=lambda: conn
    )
    trace_id = traces.save(make_trace())
    queries = [q for q, _ in conn.queries]
    assert any(q.startswith("CREATE TABLE IF NOT EXISTS traces") for q in queries)
    assert any(q.startswith("DELETE FROM traces WHERE expires_at") for q in queries)
    insert = next((q, p) for q, p in conn.queries if q.startswith("INSERT"))
    assert insert[1][0] == trace_id
    assert insert[1][2] == 100


def test_postgres_load_validates_payload_and_miss_is_none():
    trace = make_trace()
    conn = FakeConnection(row=(trace.model_dump(mode="json"),))
    traces = PostgresTraceStore("postgresql://unused", connect=lambda: conn)
    assert traces.load("some-id") == trace
    select = next(q for q, _ in conn.queries if q.startswith("SELECT"))
    # Expiry is part of the query: an expired row is a miss, not a hit.
    assert "expires_at > now()" in select

    miss = PostgresTraceStore(
        "postgresql://unused", connect=lambda: FakeConnection(row=None)
    )
    assert miss.load("no-such-id") is None


TEST_DSN = os.environ.get("TRACE_TEST_DATABASE_URL", "")


@pytest.mark.skipif(not TEST_DSN, reason="TRACE_TEST_DATABASE_URL not set")
def test_postgres_contract_against_real_database():
    traces = PostgresTraceStore(TEST_DSN, cap=3)
    traces.reset()
    try:
        trace = make_trace()
        trace_id = traces.save(trace)
        # A new store instance against the same database is the
        # restart-survival proof: nothing is held in process memory.
        assert PostgresTraceStore(TEST_DSN).load(trace_id) == trace
        assert traces.load("no-such-id") is None

        expired = PostgresTraceStore(TEST_DSN, ttl_seconds=-1)
        expired_id = expired.save(make_trace())
        assert traces.load(expired_id) is None

        ids = [traces.save(make_trace()) for _ in range(4)]
        assert traces.load(ids[0]) is None  # cap eviction, oldest first
        assert all(traces.load(i) is not None for i in ids[1:])
    finally:
        traces.reset()
