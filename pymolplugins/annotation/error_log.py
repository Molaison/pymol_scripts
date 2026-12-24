"""Bounded local diagnostics for errors shown in Structure Annotator."""

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import re
import sqlite3
import sys

from .history_store import global_history_path
from .persistence import submit_write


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
        print(f"Structure Annotator diagnostics unavailable: {type(exc).__name__}")


def record_error(message, *, operation, error=None, source=""):
    """Queue one occurrence without retaining exceptions or delaying the UI."""
    try:
        from pymolplugins import __version__

        location = operation
        if error is None:
            error = sys.exc_info()[1]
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
        values = (operation, kind, _summary(message), location[:160], __version__, source[-512:], now, now)
        path = Path(global_history_path()).with_name("review-errors.sqlite3")
        # Each occurrence must reach SQLite, even for rapid retries of the same task.
        submit_write(object(), _store, path, values)
    except Exception as exc:
        print(f"Structure Annotator diagnostics unavailable: {type(exc).__name__}")
