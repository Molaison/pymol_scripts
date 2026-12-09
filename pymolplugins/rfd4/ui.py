"""Small native Qt components unified on the shared pymolplugins.ui design system."""

from pymol.Qt import QtCore, QtGui, QtWidgets

from pymolplugins.ui.icons import set_tool_icon
from pymolplugins.ui.panel_style import ElidedLabel
from pymolplugins.ui.tokens import HIT_TARGET, get_theme


class CompactLabel(ElidedLabel):
    """Keep the complete text for scripts/tooltips without widening the panel."""

    def __init__(self, text="", parent=None):
        super().__init__("", parent, elide_mode=QtCore.Qt.ElideRight)
        self.setText(text)

    def setText(self, text):
        super().setText(str(text))
        self.setToolTip(str(text))
        self.setPalette(QtGui.QPalette())

    def set_error(self, error=True):
        super().set_error(error)
        if error:
            palette = self.palette()
            palette.setColor(QtGui.QPalette.WindowText, QtGui.QColor(get_theme().status_error_fg))
            self.setPalette(palette)

    def sizeHint(self):
        return QtCore.QSize(min(super().sizeHint().width(), 240), self.fontMetrics().height() + 4)

    def minimumSizeHint(self):
        return QtCore.QSize(0, self.sizeHint().height())


def button(text, callback, layout):
    widget = QtWidgets.QPushButton(text)
    widget.setAutoDefault(False)
    widget.clicked.connect(callback)
    layout.addWidget(widget)
    return widget


def primary(widget):
    widget.setProperty("role", "primary")
    font = widget.font()
    font.setBold(True)
    widget.setFont(font)
    widget.setMinimumHeight(HIT_TARGET["primary_min_height"])
    return widget


def icon_button(widget, icon, tooltip):
    widget.setText("")
    widget.setIcon(widget.style().standardIcon(icon))
    widget.setToolTip(tooltip)
    widget.setAccessibleName(tooltip)
    widget.setFixedSize(HIT_TARGET["icon_button"], HIT_TARGET["icon_button"])
    return widget


def menu_button(text, layout):
    widget = QtWidgets.QPushButton(text)
    widget.setAutoDefault(False)
    widget.setMenu(QtWidgets.QMenu(widget))
    layout.addWidget(widget)
    return widget


class Disclosure(QtWidgets.QToolButton):
    def __init__(self, title, widget):
        super().__init__()
        self.content = widget
        self.setCheckable(True)
        self.setToolButtonStyle(QtCore.Qt.ToolButtonTextBesideIcon)
        self.setText(title)
        set_tool_icon(self, "right")
        widget.hide()
        self.toggled.connect(self._toggle)

    def _toggle(self, checked):
        self.content.setVisible(checked)
        set_tool_icon(self, "down" if checked else "right")


def collapsible(title, widget, layout):
    toggle = Disclosure(title, widget)
    layout.addWidget(toggle)
    layout.addWidget(widget)
    return toggle
