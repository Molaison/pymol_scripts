"""Small native Qt components unified on the shared pymolplugins.ui design system."""

from __future__ import annotations

from pymol.Qt import QtCore, QtWidgets

from pymolplugins.ui.icons import set_tool_icon
from pymolplugins.ui.panel_style import ElidedLabel
from pymolplugins.ui.tokens import HIT_TARGET, SPACING

Signal = getattr(QtCore, "Signal", None) or QtCore.pyqtSignal


def _repolish(widget: QtWidgets.QWidget) -> None:
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)


class CompactLabel(ElidedLabel):
    """Keep the complete text for scripts/tooltips without widening the panel."""

    def __init__(self, text="", parent=None):
        super().__init__("", parent, elide_mode=QtCore.Qt.ElideRight)
        self.setText(text)

    def setText(self, text):
        super().setText(str(text))
        self.setToolTip(str(text))

    def set_error(self, error=True):
        super().set_error(error)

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
    _repolish(widget)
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
    widget.setProperty("role", "chip")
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


class ActionChipButton(QtWidgets.QPushButton):
    """Compact action/toggle chip supporting left-click apply or drawer toggle & right-click clear."""

    rightClicked = Signal()

    def __init__(self, text: str, parent=None, *, checkable: bool = False, tone: str = ""):
        super().__init__(str(text), parent)
        self.setAutoDefault(False)
        self.setCheckable(bool(checkable))
        self.setProperty("role", "chip")
        if tone:
            self.setProperty("tone", tone)
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self.setContextMenuPolicy(QtCore.Qt.NoContextMenu)

    def set_active(self, active: bool) -> None:
        val = "true" if active else "false"
        if self.property("active") != val:
            self.setProperty("active", val)
            _repolish(self)

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.RightButton:
            if self.isEnabled():
                self.rightClicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)


class SegmentedControl(QtWidgets.QWidget):
    """Compact horizontal segmented toggle bar with QComboBox-compatible API.

    Replaces small 2-4 item dropdowns so every option is visible and 1-click reachable
    (Hick-Hyman / Fitts's Law / zero hidden choices).
    """

    currentIndexChanged = Signal(int)

    def __init__(self, items=(), parent=None):
        super().__init__(parent)
        self._layout = QtWidgets.QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(2)
        self._group = QtWidgets.QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: list[QtWidgets.QPushButton] = []
        self._data: list[object] = []
        self._current_index = -1
        for entry in items or ():
            if len(entry) >= 3:
                self.addItem(entry[0], entry[1], entry[2])
            elif len(entry) == 2:
                self.addItem(entry[0], entry[1])
            else:
                self.addItem(str(entry[0]), entry[0])

    def addItem(self, label: str, data=None, tooltip: str = "") -> None:
        idx = len(self._buttons)
        btn = QtWidgets.QPushButton(str(label), self)
        btn.setAutoDefault(False)
        btn.setCheckable(True)
        btn.setProperty("role", "compactSegment")
        btn.setCursor(QtCore.Qt.PointingHandCursor)
        if tooltip:
            btn.setToolTip(str(tooltip))
        self._group.addButton(btn, idx)
        self._layout.addWidget(btn, 1)
        self._buttons.append(btn)
        self._data.append(data)
        btn.clicked.connect(lambda _checked=False, i=idx: self._on_button_clicked(i))
        if self._current_index < 0:
            self._current_index = 0
            btn.setChecked(True)

    def addItems(self, labels) -> None:
        for label in labels or ():
            self.addItem(str(label), str(label))

    def clear(self) -> None:
        for btn in self._buttons:
            self._group.removeButton(btn)
            self._layout.removeWidget(btn)
            btn.hide()
            btn.deleteLater()
        self._buttons.clear()
        self._data.clear()
        self._current_index = -1

    def count(self) -> int:
        return len(self._buttons)

    def currentIndex(self) -> int:
        return self._current_index

    def currentData(self):
        if 0 <= self._current_index < len(self._data):
            return self._data[self._current_index]
        return None

    def currentText(self) -> str:
        if 0 <= self._current_index < len(self._buttons):
            return self._buttons[self._current_index].text()
        return ""

    def itemData(self, index: int):
        if 0 <= index < len(self._data):
            return self._data[index]
        return None

    def itemText(self, index: int) -> str:
        if 0 <= index < len(self._buttons):
            return self._buttons[index].text()
        return ""

    def findData(self, value) -> int:
        for idx, item in enumerate(self._data):
            if item == value:
                return idx
        return -1

    def findText(self, text: str) -> int:
        for idx, btn in enumerate(self._buttons):
            if btn.text() == str(text):
                return idx
        return -1

    def setItemEnabled(self, index: int, enabled: bool) -> None:
        if 0 <= index < len(self._buttons):
            self._buttons[index].setEnabled(bool(enabled))

    def setItemText(self, index: int, text: str) -> None:
        if 0 <= index < len(self._buttons):
            self._buttons[index].setText(str(text))

    def setCurrentIndex(self, index: int) -> None:
        if not (0 <= index < len(self._buttons)):
            return
        changed = index != self._current_index
        self._current_index = index
        with QtCore.QSignalBlocker(self._buttons[index]):
            self._buttons[index].setChecked(True)
        if changed and not self.signalsBlocked():
            self.currentIndexChanged.emit(index)

    def _on_button_clicked(self, index: int) -> None:
        if index == self._current_index:
            self._buttons[index].setChecked(True)
            return
        self._current_index = index
        if not self.signalsBlocked():
            self.currentIndexChanged.emit(index)


class ToggleSection(QtWidgets.QWidget):
    """Toggleable functional section with hairline divider, chevron, and optional count badge.

    Avoids Card Proliferation by using spacing + a subtle top hairline instead of boxed cards.
    """

    toggled = Signal(bool)

    def __init__(self, title: str, parent=None, *, expanded: bool = True, columns: int = 4):
        super().__init__(parent)
        self._base_title = str(title)
        self._badge = ""
        self._columns = max(1, int(columns))

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(SPACING["xs"])

        self.toggle = QtWidgets.QToolButton(self)
        self.toggle.setCheckable(True)
        self.toggle.setProperty("role", "sectionToggle")
        self.toggle.setToolButtonStyle(QtCore.Qt.ToolButtonTextBesideIcon)
        self.toggle.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        self.toggle.setCursor(QtCore.Qt.PointingHandCursor)
        outer.addWidget(self.toggle)

        self.body = QtWidgets.QWidget(self)
        self.grid = QtWidgets.QGridLayout(self.body)
        self.grid.setContentsMargins(0, 0, 0, SPACING["xs"])
        self.grid.setHorizontalSpacing(SPACING["xs"])
        self.grid.setVerticalSpacing(SPACING["xs"])
        outer.addWidget(self.body)

        self._items: list[QtWidgets.QWidget] = []
        self.toggle.toggled.connect(self._on_toggled)
        self._sync_title()
        self.set_expanded(expanded)

    def _sync_title(self) -> None:
        text = f"{self._base_title}  ·  {self._badge}" if self._badge else self._base_title
        self.toggle.setText(text)

    def set_badge(self, badge: str) -> None:
        text = str(badge or "").strip()
        if text != self._badge:
            self._badge = text
            self._sync_title()

    def add_chip(self, widget: QtWidgets.QWidget) -> QtWidgets.QWidget:
        idx = len(self._items)
        widget.setParent(self.body)
        self.grid.addWidget(widget, idx // self._columns, idx % self._columns)
        self._items.append(widget)
        return widget

    def clear_chips(self) -> None:
        for w in self._items:
            w.hide()
            self.grid.removeWidget(w)
            w.deleteLater()
        self._items.clear()

    def is_expanded(self) -> bool:
        return self.toggle.isChecked()

    def set_expanded(self, expanded: bool) -> None:
        val = bool(expanded)
        with QtCore.QSignalBlocker(self.toggle):
            self.toggle.setChecked(val)
        self.body.setVisible(val)
        set_tool_icon(self.toggle, "down" if val else "right")

    def _on_toggled(self, checked: bool) -> None:
        self.body.setVisible(bool(checked))
        set_tool_icon(self.toggle, "down" if checked else "right")
        self.toggled.emit(bool(checked))


class ScopePill(QtWidgets.QLabel):
    """Compact semantic scope/eligibility pill preventing Mode Error."""

    def __init__(self, text: str = "", parent=None, *, tone: str = "neutral"):
        super().__init__(str(text), parent)
        self.setProperty("role", "scopeBadge")
        self.setProperty("tone", tone)
        self.setWordWrap(True)

    def set_state(self, text: str, tone: str = "neutral") -> None:
        self.setText(str(text))
        if self.property("tone") != tone:
            self.setProperty("tone", tone)
            _repolish(self)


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
