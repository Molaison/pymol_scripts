"""Serialize captured settings writes without blocking Qt or losing errors."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from queue import Empty, Queue
import threading
import traceback


_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="annotator-settings")
_pending = {}
_lock = threading.Lock()
_errors = Queue()


def _finished(key, future):
    with _lock:
        if _pending.get(key) is future:
            _pending.pop(key, None)
    if future.cancelled():
        return
    error = future.exception()
    if error is not None:
        traceback.print_exception(type(error), error, error.__traceback__)
        _errors.put(str(error))


def submit_write(key, function, *args, **kwargs):
    """Keep the newest queued write per destination; never cancel a running write."""
    with _lock:
        previous = _pending.get(key)
    if previous is not None:
        previous.cancel()
    with _lock:
        future = _executor.submit(function, *args, **kwargs)
        _pending[key] = future
    future.add_done_callback(partial(_finished, key))
    return future


def pending_errors():
    errors = []
    while True:
        try:
            errors.append(_errors.get_nowait())
        except Empty:
            return errors


def flush_writes(timeout=30, *, key=None):
    """Wait at handoff or before rereading a destination, never on navigation."""
    with _lock:
        futures = [
            (destination, future) for destination, future in _pending.items()
            if key is None or destination == key
        ]
    for _key, future in futures:
        if not future.cancelled():
            try:
                future.result(timeout=timeout)
            except Exception:
                if not future.done():
                    raise
    with _lock:
        for destination, future in futures:
            if _pending.get(destination) is future:
                _pending.pop(destination, None)
