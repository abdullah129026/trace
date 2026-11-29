"""Bounded execution queue (Trace v2 item 3).

/execute used to hand every run straight to the server's threadpool, so
a burst of runs spawned a subprocess each and degraded the instance.
Runs now go through a small worker pool with a bounded queue: a run
past pool + queue gets a busy error at once, and the queue wait never
eats into the run's own wall timeout, which starts when a worker picks
the run up.
"""

import threading
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Callable, TypeVar

from .config import EXECUTION_MAX_WORKERS, EXECUTION_QUEUE_SIZE

T = TypeVar("T")


class ExecutionBusy(Exception):
    """The execution queue is full: pool busy and no queue slot free."""


class BoundedExecutor:
    """A worker pool with a bounded wait queue.

    Submitting takes a slot up front (one per running or queued run);
    the slot is released when the run finishes, so in_flight is the
    number of runs the instance is currently carrying.
    """

    def __init__(
        self,
        max_workers: int = EXECUTION_MAX_WORKERS,
        max_queued: int = EXECUTION_QUEUE_SIZE,
    ) -> None:
        self._max_slots = max_workers + max_queued
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="trace-exec"
        )
        self._slots = threading.BoundedSemaphore(self._max_slots)
        self._lock = threading.Lock()
        self._in_flight = 0

    def submit(self, fn: Callable[..., T], *args, **kwargs) -> Future[T]:
        if not self._slots.acquire(blocking=False):
            raise ExecutionBusy(
                f"execution queue is full "
                f"({self._max_slots} runs already running or queued)"
            )
        with self._lock:
            self._in_flight += 1

        def _done(_fut: Future[T]) -> None:
            self._slots.release()
            with self._lock:
                self._in_flight -= 1

        try:
            future = self._executor.submit(fn, *args, **kwargs)
        except Exception:
            self._slots.release()
            with self._lock:
                self._in_flight -= 1
            raise
        future.add_done_callback(_done)
        return future

    @property
    def in_flight(self) -> int:
        with self._lock:
            return self._in_flight

    def shutdown(self, wait: bool = True) -> None:
        self._executor.shutdown(wait=wait)


# The instance /execute submits through; tests replace it with a small one.
execution_queue = BoundedExecutor()
