"""Canonical package for the PymolPlugins toolkit.

The package is importable from both ordinary WSL Python and Windows Host
PyMOL.  Host-only modules import :mod:`pymol` lazily or behind an explicit
adapter boundary; pure computation lives under :mod:`pymolplugins.core`.
"""

__version__ = "0.31.0"
_installing_default_hooks = False


def _install_default_hooks() -> None:
    """Wire lazy Layer 2 providers at the package composition root (zero Qt/PyMOL)."""
    global _installing_default_hooks
    if _installing_default_hooks:
        return
    _installing_default_hooks = True
    try:
        from pymolplugins.core import parameters as _parameters
        from pymolplugins.core import remote_hooks as _remote_hooks
        from pymolplugins.core import ui_actions as _ui_actions

        def _lazy_show_presets(*args, **kwargs):
            from pymolplugins.host.show_presets import show_presets

            return show_presets(*args, **kwargs)

        def _lazy_register_completion(api, name, function):
            if not hasattr(api, "auto_arg") or not hasattr(api, "Shortcut"):
                return 0
            from pymolplugins.host.completion import register_completion

            return register_completion(api, name, function)

        def _lazy_commit_plip(cmd_api, submission, result, *, expected_current=True):
            import importlib

            controller_mod = importlib.import_module("pymolplugins.interactions.controller")
            return controller_mod.get_controller(cmd_api).commit_remote_result(
                submission, result, expected_current=expected_current
            )

        if hasattr(_ui_actions, "has_ui_action") and not _ui_actions.has_ui_action("show_presets"):
            _ui_actions.register_ui_action("show_presets", _lazy_show_presets)
        if (
            hasattr(_parameters, "set_completion_registrar")
            and getattr(_parameters, "_completion_registrar", None) is None
        ):
            _parameters.set_completion_registrar(_lazy_register_completion)
        if (
            hasattr(_remote_hooks, "register_plip_commit_handler")
            and getattr(_remote_hooks, "_plip_commit_handler", None) is None
        ):
            _remote_hooks.register_plip_commit_handler(_lazy_commit_plip)
    finally:
        _installing_default_hooks = False


_install_default_hooks()
