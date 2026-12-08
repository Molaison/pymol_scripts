"""Lightweight Layer 0 UI action registry for inverting Layer 1 -> Layer 2 calls."""

from __future__ import annotations

from typing import Any, Callable, Dict


_ACTIONS: Dict[str, Callable[..., Any]] = {}


def register_ui_action(name: str, handler: Callable[..., Any]) -> None:
    """Register a named UI action handler (for example ``show_presets``)."""
    key = str(name or "").strip()
    if not key:
        raise ValueError("UI action name must not be empty")
    if not callable(handler):
        raise TypeError(f"UI action handler for {key!r} must be callable")
    _ACTIONS[key] = handler


def has_ui_action(name: str) -> bool:
    """Return whether a UI action handler is currently registered."""
    return str(name or "").strip() in _ACTIONS


def invoke_ui_action(name: str, *args: Any, **kwargs: Any) -> Any:
    """Invoke a previously registered UI action handler."""
    key = str(name or "").strip()
    handler = _ACTIONS.get(key)
    if handler is None:
        raise RuntimeError(
            f"UI action {key!r} is not registered; ensure pymolplugins.host.plugin is loaded."
        )
    return handler(*args, **kwargs)


__all__ = ["has_ui_action", "invoke_ui_action", "register_ui_action"]
