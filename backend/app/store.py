"""Trace store: a small TraceStore interface with an in-memory backend.

v2 item 1 (persistent trace store), slice 1: the interface is extracted
here so routes keep calling save_trace/load_trace unchanged while the
backend swaps underneath. Slice 2 adds the Neon Postgres implementation
(selected when DATABASE_URL is configured on the host); the in-memory
store below stays as the local-dev fallback. Every backend honors the
same contract: ids are opaque, unknown or expired ids load as None,
and traces expire after TRACE_TTL_SECONDS (30 days).
"""

from __future__ import annotations

import threading
import time
import uuid
from collections import OrderedDict
from typing import Callable, Protocol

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


_store: TraceStore = InMemoryTraceStore()


def save_trace(trace: Trace) -> str:
    """Store a trace and return its id."""
    return _store.save(trace)


def load_trace(trace_id: str) -> Trace | None:
    return _store.load(trace_id)


def reset_store() -> None:
    """Test helper: empty the store."""
    _store.reset()
