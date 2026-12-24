"""Bounded local diagnostics shared by toolkit commands, panels and jobs."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading

_writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pymolplugins-errors")
_reports = ContextVar("pymolplugins_reports", default=0)
_LIMIT = 128
_SENSITIVE = re.compile(
    r"(?i)(authorization|bearer|pass(?:word|wd)|secret|token|api[_ -]?key|otp|verification code)"
    r"|(?:sk-|ghp_)[A-Za-z0-9_-]{10,}|://[^/\s]+@"
)
_PATH = re.compile(r"""(?:\w+://|[A-Za-z]:[\\/]|\\\\|/)[^\s'"]+""")


def _summary(message):
    # Command failures may include arbitrary user code and service responses.
    first = next((line.strip() for line in message.splitlines() if line.strip()), "")
    if _SENSITIVE.search(first):
        return "[sensitive details omitted]"
    first = re.split(r"(?i)(?<=failed): (?=/|python\b)", first)[0]
    first = re.sub(r"(?i)(command line \d+ failed:).*", r"\1 [command omitted]", first)
    return _PATH.sub("<path>", first)[:400]


def _store(path, values):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=2)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS errors (
                    operation TEXT, kind TEXT, message TEXT, location TEXT,
                    version TEXT, source TEXT, first_seen TEXT, last_seen TEXT,
                    occurrences INTEGER, PRIMARY KEY(operation, kind, message, location)
                )
            """)
            db.execute("""
                INSERT INTO errors VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(operation, kind, message, location) DO UPDATE SET
                    occurrences = occurrences + 1, last_seen = excluded.last_seen,
                    version = excluded.version, source = excluded.source
            """, values)
            db.execute("""
                DELETE FROM errors WHERE rowid IN (
                    SELECT rowid FROM errors ORDER BY last_seen DESC LIMIT -1 OFFSET ?
                )
            """, (_LIMIT,))
    except (OSError, sqlite3.Error) as exc:
        print(f"PymolPlugins diagnostics unavailable: {type(exc).__name__}")


def record_error(message=None, *, operation=None, error=None, source=""):
    """Queue one occurrence without retaining exceptions or delaying the UI."""
    try:
        from pymolplugins import __version__

        if operation is None:
            caller = sys._getframe(1)
            module = caller.f_globals.get("__name__", "").removeprefix("pymolplugins.")
            operation = f"{module}.{caller.f_code.co_name}"
        location = operation
        if error is None:
            error = message if isinstance(message, BaseException) else sys.exc_info()[1]
        if error is not None and getattr(error, "_pymolplugins_reported", False):
            return
        if message is None:
            message = error
        if message is None:
            return
        trace = getattr(error, "__traceback__", None)
        while trace:
            code = trace.tb_frame.f_code
            location = f"{Path(code.co_filename).name}:{trace.tb_lineno} {code.co_name}"
            trace = trace.tb_next
        kind = type(error).__name__ if error is not None else "Feedback"
        source = str(source)
        if "://" in source or _SENSITIVE.search(source):
            source = "[private source]"
        now = datetime.now(timezone.utc).isoformat()
        values = (operation, kind, _summary(str(message)), location[:160], __version__, source[-512:], now, now)
        # Preserve the original log and isolated Host history directories.
        history = os.environ.get("PYMOLPLUGINS_ANNOTATOR_HISTORY", "").strip()
        directory = Path(history).expanduser().absolute().parent if history else Path.home() / ".pymolplugins"
        _writer.submit(_store, directory / "review-errors.sqlite3", values)
        _reports.set(_reports.get() + 1)
        if isinstance(error, BaseException):
            error._pymolplugins_reported = True
    except Exception as exc:
        print(f"PymolPlugins diagnostics unavailable: {type(exc).__name__}")


def monitored_command(name, callback):
    """Keep PyMOL's callback contract, including structured failure returns."""
    @wraps(callback)
    def invoke(*args, **kwargs):
        before = _reports.get()
        try:
            result = callback(*args, **kwargs)
        except Exception as exc:
            if _reports.get() == before:
                record_error(exc, operation=name)
            raise
        if isinstance(result, dict) and _reports.get() == before:
            status = result.get("status")
            if status in ("error", "failed", "partial_error", "degraded", "unreachable") or result.get("ok") is False:
                detail = result.get("error") or result.get("message") or result.get("errors")
                record_error(detail or status or "Command failed", operation=name)
        return result

    invoke._pymolplugins_monitored = True
    return invoke


def _uncaught(error, trace):
    while trace:
        frame = trace.tb_frame
        module = frame.f_globals.get("__name__", "")
        if module.startswith("pymolplugins."):
            operation = module.removeprefix("pymolplugins.") + "." + frame.f_code.co_name
            record_error(error, operation=operation)
            return
        trace = trace.tb_next


def install_exception_hooks():
    """Observe uncaught toolkit callbacks and threads, preserving the host's handlers."""
    previous = sys.excepthook
    thread_previous = threading.excepthook

    def on_error(kind, error, trace):
        try:
            _uncaught(error, trace)
        finally:
            previous(kind, error, trace)

    def on_thread_error(args):
        try:
            _uncaught(args.exc_value, args.exc_traceback)
        finally:
            thread_previous(args)

    if not getattr(previous, "_pymolplugins_monitored", False):
        on_error._pymolplugins_monitored = True
        sys.excepthook = on_error
    if not getattr(thread_previous, "_pymolplugins_monitored", False):
        on_thread_error._pymolplugins_monitored = True
        threading.excepthook = on_thread_error
