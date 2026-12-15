"""Bounded wall-clock measurements for Structure Annotator operations."""

from collections import deque
from threading import Lock
from time import perf_counter


_samples = deque(maxlen=256)
_lock = Lock()
_enabled = False
_generation = 0


def begin():
    """Capture the current recording session and start time when enabled."""
    with _lock:
        if _enabled:
            return _generation, perf_counter()
    return None


def finish(operation, start):
    """Record elapsed milliseconds only in the session that started the operation."""
    if start is None:
        return
    generation, started = start
    elapsed = round((perf_counter() - started) * 1000, 3)
    with _lock:
        if _enabled and generation == _generation:
            _samples.append((operation, elapsed))


def report(action):
    """Control recording and return a snapshot without source paths or row values."""
    global _enabled, _generation
    action = str(action).strip().lower()
    with _lock:
        if action in ("on", "off"):
            _enabled = action == "on"
            if not _enabled:
                _generation += 1
        elif action == "clear":
            _samples.clear()
            _generation += 1
        elif action != "show":
            raise ValueError("Use pp_perf on, off, show or clear")
        return {"enabled": _enabled, "limit": _samples.maxlen,
                "samples": [{"operation": op, "ms": ms} for op, ms in _samples]}
