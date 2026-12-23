"""Run in PyMOL to swap the installed toolkit with the previous local build.

If PyMOL cannot start, run with its bundled python.exe while PyMOL is closed.
"""


def switch_plugin():
    """Swap two complete installations and refresh the calling PyMOL session."""
    from pathlib import Path
    import sys

    from_host = "pymol" in sys.modules
    if from_host:
        from pymolplugins.host import plugin

        active = Path(plugin.__file__).resolve().parents[2]
        if active.name != "pymol_plugins":
            raise RuntimeError("Switching requires a Plugin Manager installation.")
    else:
        active = Path(sys.prefix) / "Lib/site-packages/pmg_tk/startup/pymol_plugins"
    previous = active.with_name(".pymol_plugins-previous")
    holding = active.with_name(".pymol_plugins-switching")
    for root in (active, previous):
        if not (root / "pymolplugins/host/plugin.py").is_file() or not (root / "__init__.py").is_file():
            raise RuntimeError(f"Missing toolkit installation at {root}")

    if from_host:
        annotator = sys.modules.get("pymolplugins.annotation.plugin")
        panel = getattr(annotator, "_panel", None)
        if panel and (panel._csv_task_id or panel._pending_navigation is not None or panel._batch_is_busy()):
            raise RuntimeError("Finish the current Review or Batch operation before switching.")

    # All three names share a volume. On Windows rename refuses an occupied name.
    active.rename(holding)
    try:
        previous.rename(active)
        try:
            if from_host:
                plugin.pp_reload()
                if panel and panel.review and panel.review.form:
                    # An older controller may have no draft indicator of its own.
                    if hasattr(panel, "draft_label"):
                        panel.draft_label.hide()
                    panel.review._refresh_actions()
            holding.rename(previous)
        except BaseException:
            active.rename(previous)
            raise
    except BaseException:
        holding.rename(active)
        if from_host:
            plugin.pp_reload()
        raise
    print(f"Switched PymolPlugins. Run again to restore {previous}.")


switch_plugin()
