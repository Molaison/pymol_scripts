"""Layer-0 remote job completion hooks breaking Layer-1 remote <-> interactions cycles."""

from __future__ import annotations

import sys
from typing import Any, Callable, Optional


class RemoteStaleResultError(RuntimeError):
    """Base error raised when an asynchronous remote result is stale at commit time."""


_plip_commit_handler: Optional[Callable[..., Any]] = None


def register_plip_commit_handler(handler: Optional[Callable[..., Any]]) -> None:
    """Register the Layer-1 handler that commits completed PLIP interaction jobs."""
    global _plip_commit_handler
    _plip_commit_handler = handler


def get_plip_commit_handler() -> Optional[Callable[..., Any]]:
    """Return the active PLIP commit handler, installing package defaults if needed."""
    global _plip_commit_handler
    if _plip_commit_handler is None:
        root = sys.modules.get("pymolplugins")
        installer = getattr(root, "_install_default_hooks", None) if root is not None else None
        if callable(installer):
            installer()
    return _plip_commit_handler


def commit_plip_result(
    cmd_api: Any,
    submission: Any,
    result: Any,
    *,
    expected_current: bool = True,
) -> Any:
    """Commit a completed PLIP interaction payload through the registered handler."""
    handler = get_plip_commit_handler()
    if handler is None:
        raise RuntimeError(
            "No PLIP interaction commit handler is registered. "
            "Import pymolplugins or pymolplugins.interactions.controller first."
        )
    return handler(cmd_api, submission, result, expected_current=expected_current)


__all__ = [
    "RemoteStaleResultError",
    "commit_plip_result",
    "get_plip_commit_handler",
    "register_plip_commit_handler",
]
