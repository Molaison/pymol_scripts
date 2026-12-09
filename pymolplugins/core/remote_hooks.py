"""Layer-0 remote job completion hooks breaking Layer-1 remote <-> interactions cycles."""

from __future__ import annotations

import sys
from typing import Any, Callable, Optional


class RemoteStaleResultError(RuntimeError):
    """Base error raised when an asynchronous remote result is stale at commit time."""

    status = "stale"


_STALE_ERROR_NAMES = frozenset({"RemoteStaleResultError", "RemoteInteractionStaleError"})
_plip_commit_handler: Optional[Callable[..., Any]] = None


def is_stale_result_error(exc: BaseException) -> bool:
    """Return True for RemoteStaleResultError, even across live hot-reload upgrades."""
    if isinstance(exc, RemoteStaleResultError):
        return True
    if getattr(exc, "status", None) == "stale":
        if type(exc).__name__ in _STALE_ERROR_NAMES:
            return True
    return False


def register_plip_commit_handler(handler: Optional[Callable[..., Any]]) -> None:
    """Register the Layer-1 handler that commits completed PLIP interaction jobs."""
    global _plip_commit_handler
    _plip_commit_handler = handler


def _loaded_controller_fallback() -> Optional[Callable[..., Any]]:
    """Fallback for mixed-version hot-reloads where pre-Phase-7 modules are already resident."""
    controller_mod = sys.modules.get("pymolplugins.interactions.controller")
    get_controller = getattr(controller_mod, "get_controller", None)
    if not callable(get_controller):
        return None

    def _fallback(cmd_api: Any, submission: Any, result: Any, *, expected_current: bool = True) -> Any:
        return get_controller(cmd_api).commit_remote_result(
            submission, result, expected_current=expected_current
        )

    return _fallback


def get_plip_commit_handler() -> Optional[Callable[..., Any]]:
    """Return the active PLIP commit handler, installing package defaults if needed."""
    global _plip_commit_handler
    if _plip_commit_handler is None:
        root = sys.modules.get("pymolplugins")
        installer = getattr(root, "_install_default_hooks", None) if root is not None else None
        if callable(installer):
            installer()
    if _plip_commit_handler is not None:
        return _plip_commit_handler
    return _loaded_controller_fallback()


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
    "is_stale_result_error",
    "register_plip_commit_handler",
]
