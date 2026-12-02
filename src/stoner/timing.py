"""Collect elapsed time by operation and CPU time for the current thread."""

from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from time import perf_counter, thread_time

_current = ContextVar("incident_timings", default=None)
_inactive = nullcontext()


@contextmanager
def capture():
    timings = {}
    token = _current.set(timings)
    cpu_start = thread_time()
    try:
        yield timings
    finally:
        timings["thread_cpu"] = (thread_time() - cpu_start) * 1000
        _current.reset(token)


@contextmanager
def _measure(timings, name):
    start = perf_counter()
    try:
        yield
    finally:
        timings[name] = timings.get(name, 0.0) + (perf_counter() - start) * 1000


def measure(name):
    timings = _current.get()
    return _inactive if timings is None else _measure(timings, name)
