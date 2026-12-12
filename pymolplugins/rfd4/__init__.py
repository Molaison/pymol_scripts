"""RFD4-Proteina workflow, opened lazily by the PymolPlugins menu."""

_DOCK = None


def open_panel():
    global _DOCK
    from pymol.Qt import QtCore, QtWidgets
    from .panel import WorkflowPanel

    class _Rfd4DockWidget(QtWidgets.QDockWidget):
        """Dock container ensuring panel cleanup runs on actual dock close and re-open resets state."""

        def closeEvent(self, event):
            widget = self.widget()
            if widget is not None and hasattr(widget, "cleanup_for_close"):
                try:
                    widget.cleanup_for_close()
                except Exception:
                    pass
            super().closeEvent(event)

        def showEvent(self, event):
            widget = self.widget()
            if widget is not None and hasattr(widget, "reopen_after_close"):
                try:
                    widget.reopen_after_close()
                except Exception:
                    pass
            super().showEvent(event)

    if _DOCK is None:
        try:
            from pymol.gui import get_qtwindow
            parent = get_qtwindow()
        except (ImportError, AttributeError):
            parent = None
        _DOCK = _Rfd4DockWidget("RFD4 · Proteina", parent)
        _DOCK.setObjectName("RFD4ProteinaDock")
        panel = WorkflowPanel(_DOCK)
        _DOCK.setWidget(panel)
        _DOCK.visibilityChanged.connect(panel.workspace_visibility_changed)
        _DOCK.setMinimumWidth(420)
        if parent is not None and hasattr(parent, "addDockWidget"):
            parent.addDockWidget(QtCore.Qt.LeftDockWidgetArea, _DOCK)
        else:
            _DOCK.setFloating(True)
            _DOCK.resize(550, 780)
    else:
        widget = _DOCK.widget()
        if widget is not None and hasattr(widget, "reopen_after_close"):
            widget.reopen_after_close()
    _DOCK.show()
    _DOCK.raise_()
    return _DOCK
