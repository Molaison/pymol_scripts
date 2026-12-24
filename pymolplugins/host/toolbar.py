"""Single-click access to the primary tools in the PyMOL main window."""

from pathlib import Path
from traceback import print_exc
from pymolplugins.core.diagnostics import record_error


def _set_switch_label(action, active):
    from .version_switch import ROLLBACK_MARKER

    if (active / ROLLBACK_MARKER).is_file():
        action.setText("Restore latest")
        action.setToolTip("Previous plugin build active. Restore the latest build and reload now.")
    else:
        action.setText("Roll back")
        action.setToolTip("Switch to the previous plugin build and reload now.")


def update_switch_button(message):
    """Reflect a completed switch from the toolbar, menu or recovery script."""
    from pymol.gui import get_qtwindow
    from pymol.Qt import QtWidgets

    window = get_qtwindow()
    if isinstance(window, QtWidgets.QMainWindow):
        toolbar = window.findChild(QtWidgets.QToolBar, "pymolplugins-toolbar")
        if toolbar:
            for action in toolbar.actions():
                if action.objectName() == "pymolplugins-rollback":
                    _set_switch_label(action, Path(__file__).resolve().parents[2])
        window.statusBar().showMessage(message, 8000)


def _install_switch(toolbar, launch):
    from pymol.plugins import addmenuitemqt
    from .version_switch import installed, switch_plugin

    active = Path(__file__).resolve().parents[2]
    if active.name != "pymol_plugins" or not installed(active.with_name(".pymol_plugins-previous")):
        return
    toolbar.addSeparator()
    action = toolbar.addAction("Roll back")
    action.setObjectName("pymolplugins-rollback")
    _set_switch_label(action, active)
    action.triggered.connect(lambda _checked: launch(switch_plugin))
    addmenuitemqt("PymolPlugins|Maintenance|Switch plugin version", action.trigger)


def install_toolbar(entries, focus_callback=None):
    try:
        from pymol.gui import get_qtwindow
        from pymol.Qt import QtCore, QtWidgets
    except ImportError:
        return
    window = get_qtwindow()
    if not isinstance(window, QtWidgets.QMainWindow):
        return
    if window.findChild(QtWidgets.QToolBar, "pymolplugins-toolbar") is not None:
        return

    def launch(callback):
        try:
            callback()
        except Exception as error:
            record_error(error, operation=f"toolbar.{getattr(callback, '__name__', 'action')}")
            print_exc()
            window.statusBar().showMessage(str(error), 8000)

    toolbar = QtWidgets.QToolBar("PymolPlugins", window)
    toolbar.setObjectName("pymolplugins-toolbar")
    toolbar.setMovable(False)
    toolbar.setFloatable(False)
    toolbar.setToolButtonStyle(QtCore.Qt.ToolButtonTextOnly)
    for text, description, callback in entries:
        action = toolbar.addAction(text)
        action.setToolTip(description)
        if callback is focus_callback:
            action.setCheckable(True)
            action.setObjectName("pymolplugins-focus")
        action.triggered.connect(lambda _checked, run=callback: launch(run))
    _install_switch(toolbar, launch)
    area = QtCore.Qt.TopToolBarArea
    main_toolbar = getattr(window, "topToolBar", None)
    if main_toolbar is not None:
        window.addToolBarBreak(area)
        main_toolbar.visibilityChanged.connect(toolbar.setVisible)
    window.addToolBar(area, toolbar)


def set_focus_active(active):
    try:
        from pymol.gui import get_qtwindow
        from pymol.Qt import QtWidgets
    except ImportError:
        return
    window = get_qtwindow()
    if isinstance(window, QtWidgets.QMainWindow):
        toolbar = window.findChild(QtWidgets.QToolBar, "pymolplugins-toolbar")
        if toolbar:
            for action in toolbar.actions():
                if action.objectName() == "pymolplugins-focus":
                    action.setChecked(active)
                    return
