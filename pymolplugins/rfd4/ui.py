"""Small native Qt components unified on the shared pymolplugins.ui design system."""

from pymol.Qt import QtCore, QtGui, QtWidgets

from pymolplugins.ui.icons import set_tool_icon
from pymolplugins.ui.panel_style import ElidedLabel
from pymolplugins.ui.tokens import HIT_TARGET, SPACING, get_theme

Signal = getattr(QtCore, "Signal", None) or QtCore.pyqtSignal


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


def chip_button(text, callback=None, checkable=False, tooltip="") -> QtWidgets.QPushButton:
    """Create a compact token-styled pill or toggle button."""
    widget = QtWidgets.QPushButton(str(text))
    widget.setAutoDefault(False)
    widget.setCheckable(bool(checkable))
    widget.setProperty("role", "choice" if checkable else "compact")
    widget.setCursor(QtCore.Qt.PointingHandCursor)
    if tooltip:
        widget.setToolTip(str(tooltip))
    if callable(callback):
        widget.clicked.connect(callback)
    return widget


def section_label(text) -> QtWidgets.QLabel:
    """Create a muted bold micro-header label."""
    label = QtWidgets.QLabel(str(text))
    label.setProperty("role", "muted")
    font = label.font()
    font.setBold(True)
    label.setFont(font)
    return label


class MultiSelectChipGroup(QtWidgets.QWidget):
    """Responsive grid of checkable chip buttons for multi-select toggles."""

    selectionChanged = Signal(list)

    def __init__(self, parent=None, columns: int = 3):
        super().__init__(parent)
        self._columns = max(1, int(columns))
        self._buttons: list[tuple[str, QtWidgets.QPushButton]] = []
        self._grid = QtWidgets.QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(SPACING["xs"])
        self._grid.setVerticalSpacing(SPACING["xs"])

    def set_columns(self, columns: int) -> None:
        self._columns = max(1, int(columns))
        if not self._buttons:
            return
        for _, btn in self._buttons:
            self._grid.removeWidget(btn)
        for index, (_, btn) in enumerate(self._buttons):
            self._grid.addWidget(btn, index // self._columns, index % self._columns)

    def set_items(self, items) -> None:
        """Populate chip buttons from ``(id, label, tooltip)`` tuples."""
        previous = set(self.selected_ids())
        for _, btn in self._buttons:
            btn.hide()
            self._grid.removeWidget(btn)
            btn.deleteLater()
        self._buttons = []

        for index, entry in enumerate(items or ()):
            if len(entry) >= 3:
                item_id, label, tooltip = entry[0], entry[1], entry[2]
            else:
                item_id, label, tooltip = entry[0], entry[1], ""
            key = str(item_id)
            btn = chip_button(label, checkable=True, tooltip=tooltip)
            btn.setParent(self)
            btn.setProperty("chipId", key)
            btn.setChecked(key in previous)
            btn.toggled.connect(self._on_toggled)
            self._grid.addWidget(btn, index // self._columns, index % self._columns)
            self._buttons.append((key, btn))

    def _on_toggled(self, _checked: bool = False) -> None:
        self.selectionChanged.emit(self.selected_ids())

    def selected_ids(self) -> list[str]:
        return [item_id for item_id, btn in self._buttons if btn.isChecked()]

    def set_selected_ids(self, ids) -> None:
        wanted = {str(item_id) for item_id in (ids or ())}
        for item_id, btn in self._buttons:
            with QtCore.QSignalBlocker(btn):
                btn.setChecked(item_id in wanted)

    def button_for(self, item_id: str):
        key = str(item_id)
        for current_id, btn in self._buttons:
            if current_id == key:
                return btn
        return None
