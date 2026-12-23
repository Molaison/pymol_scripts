"""Swap two local PyMOL builds, including from the offline recovery script."""

from pathlib import Path
import sys


ROLLBACK_MARKER = ".pymolplugins-rollback"


def installed(root):
    """Return whether root contains a complete plugin entry point."""
    return (root / "__init__.py").is_file() and (root / "pymolplugins/host/plugin.py").is_file()


def _idle_panel():
    annotator = sys.modules.get("pymolplugins.annotation.plugin")
    panel = getattr(annotator, "_panel", None)
    if panel and (panel._csv_task_id or panel._pending_navigation is not None or panel._batch_is_busy()):
        raise RuntimeError("Finish the current Review or Batch operation before switching.")
    updates = sys.modules.get("pymolplugins.host.updater_widgets")
    controller = getattr(updates, "_controller", None)
    if controller and (controller.busy or controller.restart_required):
        raise RuntimeError("Finish the plugin update before switching versions.")
    return panel


def _reload(plugin, panel):
    plugin.pp_reload()
    if panel and panel.review and panel.review.form:
        # Older controllers may not manage a draft indicator.
        if hasattr(panel, "draft_label"):
            panel.draft_label.hide()
        panel.review._refresh_actions()


def switch_plugin():
    """Swap the installed toolkit with the alternate build and refresh PyMOL."""
    plugin = None
    if "pymol" in sys.modules:
        from pymolplugins.host import plugin

        active = Path(plugin.__file__).resolve().parents[2]
        if active.name != "pymol_plugins":
            raise RuntimeError("Switching requires a Plugin Manager installation.")
        panel = _idle_panel()
    else:
        active = Path(sys.prefix) / "Lib/site-packages/pmg_tk/startup/pymol_plugins"
    previous = active.with_name(".pymol_plugins-previous")
    holding = active.with_name(".pymol_plugins-switching")
    for root in (active, previous):
        if not installed(root):
            raise RuntimeError(f"Missing toolkit installation at {root}")
    if holding.exists():
        raise RuntimeError("A plugin version switch is already in progress.")

    # Keep the direction with the fallback, including across PyMOL restarts.
    restoring = (active / ROLLBACK_MARKER).is_file()
    if not restoring:
        (previous / ROLLBACK_MARKER).touch()
    active.rename(holding)
    try:
        previous.rename(active)
        try:
            if plugin:
                _reload(plugin, panel)
            holding.rename(previous)
        except BaseException:
            active.rename(previous)
            raise
    except BaseException:
        holding.rename(active)
        if plugin:
            _reload(plugin, panel)
        raise

    message = "Restored the latest plugin build." if restoring else "Rolled back to the previous plugin build."
    print(message)
    toolbar = sys.modules.get("pymolplugins.host.toolbar")
    if hasattr(toolbar, "update_switch_button"):
        toolbar.update_switch_button(message)
