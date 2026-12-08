"""Checked single-line PyMOL command execution helper (Layer 0).

PyMOL 3.1's public ``cmd.do`` catches parser/CmdException failures and returns
``None`` for both success and failure. This helper appends a same-line Python
acknowledgement token so callers can distinguish completed commands from aborted
parser lines without leaving temporary selections in the scene.
"""

from __future__ import annotations

import threading
import uuid


_PENDING_EXECUTIONS: dict[str, threading.Event] = {}


class ForeachCommandError(RuntimeError):
    """Raised when PyMOL's command parser does not finish a command line."""


def _complete_execution(token: str) -> None:
    """A late parser acknowledgement must not create objects or revive state."""
    completed = _PENDING_EXECUTIONS.get(token)
    if completed is not None:
        completed.set()


def _validate_command_line(command: str) -> None:
    """Reject inputs which ``cmd.do`` would dispatch as independent lines."""
    if "\n" in command or "\r" in command:
        raise ValueError(
            "pp_foreach command templates must render one physical PyMOL command line"
        )
    if "\x00" in command:
        raise ValueError("pp_foreach command templates must not contain NUL bytes")


def _execute_checked(command_api, command: str) -> None:
    """Execute one parser line and verify that parsing reached its end."""
    _validate_command_line(command)
    token = uuid.uuid4().hex
    completed = threading.Event()
    _PENDING_EXECUTIONS[token] = completed
    wrapped = (
        command.rstrip()
        + "; /__import__('pymolplugins.core.exec_checked', "
        "fromlist=['_complete_execution'])._complete_execution('"
        + token
        + "')"
    )
    dispatched_error = None
    acknowledged = False
    try:
        command_api.do(wrapped, echo=0)
        acknowledged = completed.is_set()
    except Exception as exc:
        dispatched_error = exc
    finally:
        _PENDING_EXECUTIONS.pop(token, None)

    if dispatched_error is not None:
        raise ForeachCommandError(
            "PyMOL command dispatch raised %s: %s"
            % (type(dispatched_error).__name__, dispatched_error)
        ) from dispatched_error
    if not acknowledged:
        raise ForeachCommandError(
            "PyMOL parser did not complete the command; inspect the PyMOL "
            "console for the parser/CmdException detail"
        )


__all__ = [
    "ForeachCommandError",
    "_PENDING_EXECUTIONS",
    "_complete_execution",
    "_execute_checked",
    "_validate_command_line",
]
