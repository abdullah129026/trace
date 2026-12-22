"""Trace store: a small TraceStore interface with two backends.

v2 item 1 (persistent trace store): routes call save_trace/load_trace
unchanged while the backend swaps underneath. When DATABASE_URL is
configured on the host (Neon Postgres, his call 2026-12-13), traces
live in Postgres and survive a backend restart; without it, the
in-memory store is the local-dev fallback. Every backend honors the
same contract: ids are opaque, unknown or expired ids load as None,
and traces expire after TRACE_TTL_SECONDS (30 days).

Failure mode (his call 2026-12-20): if the database is configured but
unreachable, operations raise and the API answers 500. There is no
silent in-memory fallback: a trace must never look saved and then
vanish on restart.
"""

from __future__ import annotations

import os
import threading
import time
import uuid
from collections import OrderedDict
from typing import Callable, Mapping, Protocol

from .config import TRACE_STORE_CAP, TRACE_TTL_SECONDS
from .trace_schema import Trace


class TraceStore(Protocol):
    def save(self, trace: Trace) -> str: ...
    def load(self, trace_id: str) -> Trace | None: ...
    def reset(self) -> None: ...


class InMemoryTraceStore:
    """Thread-safe in-memory traces with TTL expiry and a size cap.

    Eviction is oldest-first past the cap (the v1 behavior; loads do not
    refresh position). Expired entries are purged on save before any live
    entry is evicted, and an expired id loads as None.
    """

    def __init__(
        self,
        cap: int = TRACE_STORE_CAP,
        ttl_seconds: float = TRACE_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._cap = cap
        self._ttl_seconds = ttl_seconds
        self._clock = clock
        self._lock = threading.Lock()
        # trace_id -> (trace, expires_at on the injected clock)
        self._traces: OrderedDict[str, tuple[Trace, float]] = OrderedDict()

    def save(self, trace: Trace) -> str:
        trace_id = uuid.uuid4().hex
        with self._lock:
            self._purge_expired()
            self._traces[trace_id] = (trace, self._clock() + self._ttl_seconds)
            while len(self._traces) > self._cap:
                self._traces.popitem(last=False)
        return trace_id

    def load(self, trace_id: str) -> Trace | None:
        with self._lock:
            entry = self._traces.get(trace_id)
            if entry is None:
                return None
            trace, expires_at = entry
            if self._clock() >= expires_at:
                del self._traces[trace_id]
                return None
            return trace

    def reset(self) -> None:
        """Test helper: empty the store."""
        with self._lock:
            self._traces.clear()

    def _purge_expired(self) -> None:
        # Caller holds the lock. Insertion order is expiry order (one TTL
        # for all entries), so stop at the first live entry.
        now = self._clock()
        while self._traces:
            oldest_id = next(iter(self._traces))
            if self._traces[oldest_id][1] > now:
                break
            del self._traces[oldest_id]


_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS traces (
    seq bigint GENERATED ALWAYS AS IDENTITY,
    id text PRIMARY KEY,
    payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL
)
"""


class PostgresTraceStore:
    """Traces in Postgres (Neon), one row per trace, payload as jsonb.

    Expiry is enforced on load (expires_at in the past loads as None)
    and expired rows are purged on save. No size cap by default: the
    30-day expiry bounds growth, and evicting live playback links to
    fit a count would defeat persistence. cap exists for the contract
    tests and as an emergency bound if the table ever needs one.

    A fresh connection per operation: the pooled Neon endpoint absorbs
    that, and there is no pool to leak or go stale across restarts.
    Connection and query errors propagate to the caller (hard fail).
    """

    def __init__(
        self,
        dsn: str,
        cap: int | None = None,
        ttl_seconds: float = TRACE_TTL_SECONDS,
        connect: Callable | None = None,
    ) -> None:
        self._dsn = dsn
        self._cap = cap
        self._ttl_seconds = ttl_seconds
        self._connect = connect or self._default_connect
        self._table_ready = False
        self._lock = threading.Lock()

    def _default_connect(self):
        # Lazy import: the in-memory fallback must keep working on a
        # checkout where psycopg is not installed yet.
        import psycopg

        return psycopg.connect(self._dsn, connect_timeout=5)

    def _run(self, work):
        """Run work(cursor) in one transaction, creating the table first."""
        with self._lock:
            with self._connect() as conn:
                with conn.cursor() as cur:
                    if not self._table_ready:
                        cur.execute(_CREATE_TABLE)
                    result = work(cur)
            # Only a committed transaction proves the table exists; a
            # failure above rolls the DDL back and the next call retries.
            self._table_ready = True
            return result

    def save(self, trace: Trace) -> str:
        from psycopg.types.json import Jsonb

        trace_id = uuid.uuid4().hex
        payload = Jsonb(trace.model_dump(mode="json"))

        def work(cur):
            cur.execute("DELETE FROM traces WHERE expires_at <= now()")
            cur.execute(
                "INSERT INTO traces (id, payload, expires_at) "
                "VALUES (%s, %s, now() + make_interval(secs => %s))",
                (trace_id, payload, self._ttl_seconds),
            )
            if self._cap is not None:
                # Keep the newest cap rows; seq breaks created_at ties.
                cur.execute(
                    "DELETE FROM traces WHERE id IN ("
                    "SELECT id FROM traces ORDER BY seq DESC OFFSET %s)",
                    (self._cap,),
                )

        self._run(work)
        return trace_id

    def load(self, trace_id: str) -> Trace | None:
        def work(cur):
            cur.execute(
                "SELECT payload FROM traces "
                "WHERE id = %s AND expires_at > now()",
                (trace_id,),
            )
            return cur.fetchone()

        row = self._run(work)
        if row is None:
            return None
        return Trace.model_validate(row[0])

    def reset(self) -> None:
        """Test helper: empty the store."""
        self._run(lambda cur: cur.execute("DELETE FROM traces"))


def select_store(env: Mapping[str, str] | None = None) -> TraceStore:
    """Postgres when DATABASE_URL is configured, in-memory otherwise."""
    env = os.environ if env is None else env
    dsn = env.get("DATABASE_URL", "").strip()
    if dsn:
        return PostgresTraceStore(dsn)
    return InMemoryTraceStore()


_store: TraceStore = select_store()


def save_trace(trace: Trace) -> str:
    """Store a trace and return its id."""
    return _store.save(trace)


def load_trace(trace_id: str) -> Trace | None:
    return _store.load(trace_id)


def reset_store() -> None:
    """Test helper: empty the store."""
    _store.reset()
