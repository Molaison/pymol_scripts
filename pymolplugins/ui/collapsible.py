"""Reusable Qt collapsible section and enum compatibility helper."""

from pymol.Qt import QtCore, QtWidgets

from .icons import set_tool_icon


def qt_enum(group, name):
    """Resolve a Qt enum across PyQt5 / PyQt6 / PySide2 / PySide6."""
    value = getattr(QtCore.Qt, name, None)
    return value if value is not None else getattr(getattr(QtCore.Qt, group), name)


class CollapsibleSection(QtWidgets.QWidget):
    def __init__(self, title, parent=None, expanded=False):
        super().__init__(parent)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.toggle = QtWidgets.QToolButton()
        self.toggle.setText(title)
        self.toggle.setCheckable(True)
        self.toggle.setToolButtonStyle(qt_enum("ToolButtonStyle", "ToolButtonTextBesideIcon"))
        self.content = QtWidgets.QWidget()
        layout.addWidget(self.toggle)
        layout.addWidget(self.content)
        self.toggle.toggled.connect(self.set_expanded)
        self.toggle.setChecked(bool(expanded))
        self.set_expanded(bool(expanded))

    def set_expanded(self, expanded):
        self.content.setVisible(bool(expanded))
        set_tool_icon(self.toggle, "down" if expanded else "right")


__all__ = ["CollapsibleSection", "qt_enum"]
