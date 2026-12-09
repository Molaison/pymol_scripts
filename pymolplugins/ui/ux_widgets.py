"""Shared user-centered Qt interaction widgets for Phase 8 UX upgrades.

Provides:
- ``ActiveModeChipBar``: removable status chips preventing Mode Error.
- ``InlineJumpBadge``: clickable ``current / total`` badge with in-place jump editing.
- ``ShortcutCheatSheetDialog``: non-modal keyboard shortcut cheat sheet.
"""

from __future__ import annotations

from typing import Callable, Iterable, List, Optional, Sequence, Tuple

from pymol.Qt import QtCore, QtGui, QtWidgets

from .interactions import set_inline_validity
from .panel_style import apply_style
from .tokens import SPACING


class ActiveModeChipBar(QtWidgets.QFrame):
    """Compact horizontal bar of removable active-mode/filter chips (anti-Mode-Error)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("activeModeChipBar")
        self.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
        self.setMinimumWidth(0)

        outer = QtWidgets.QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._scroll = QtWidgets.QScrollArea(self)
        self._scroll.setObjectName("activeModeChipScroll")
        self._scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self._scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
        self._scroll.setFocusPolicy(QtCore.Qt.NoFocus)
        self._scroll.setSizePolicy(
            QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed
        )
        self._scroll.setMinimumWidth(0)
        self._scroll.viewport().setAutoFillBackground(False)

        self._container = QtWidgets.QWidget(self._scroll)
        self._container.setAutoFillBackground(False)
        self._layout = QtWidgets.QHBoxLayout(self._container)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(SPACING["xs"])
        self._layout.addStretch(1)
        self._scroll.setWidget(self._container)
        outer.addWidget(self._scroll)

        self._chips: List[QtWidgets.QPushButton] = []
        self._chip_keys: Tuple[str, ...] = ()
        self.hide()

    @property
    def chip_keys(self) -> Tuple[str, ...]:
        return self._chip_keys

    def minimumSizeHint(self) -> QtCore.QSize:
        return QtCore.QSize(0, self.minimumHeight())

    def sizeHint(self) -> QtCore.QSize:
        return QtCore.QSize(0, self._target_height())

    def _target_height(self) -> int:
        if not self._chips:
            return 0
        row_h = max(btn.sizeHint().height() for btn in self._chips)
        scroll = getattr(self, "_scroll", None)
        container = getattr(self, "_container", None)
        if scroll is None or container is None:
            return row_h
        sb = scroll.horizontalScrollBar()
        viewport_w = scroll.viewport().width()
        content_w = container.sizeHint().width()
        needs_sb = sb.isVisible() or (viewport_w > 0 and content_w > viewport_w)
        sb_h = max(6, sb.sizeHint().height()) if needs_sb else 0
        return row_h + sb_h + 2

    def _sync_scroll_height(self) -> None:
        scroll = getattr(self, "_scroll", None)
        if scroll is None or not self._chips:
            return
        target_h = self._target_height()
        if scroll.minimumHeight() != target_h or scroll.maximumHeight() != target_h:
            scroll.setFixedHeight(target_h)
        if self.minimumHeight() != target_h or self.maximumHeight() != target_h:
            self.setFixedHeight(target_h)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_scroll_height()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QtCore.QEvent.FontChange, QtCore.QEvent.StyleChange):
            self._sync_scroll_height()

    def eventFilter(self, obj, event):
        if event.type() == QtCore.QEvent.FocusIn:
            scroll = getattr(self, "_scroll", None)
            if scroll is not None and isinstance(obj, QtWidgets.QWidget):
                scroll.ensureWidgetVisible(obj, 12, 0)
        return super().eventFilter(obj, event)

    def _invoke_chip(self, button: QtWidgets.QPushButton) -> None:
        cb = getattr(button, "_chip_callback", None)
        if callable(cb):
            cb()

    def set_chips(
        self,
        specs: Sequence[Tuple[str, str, str, Optional[Callable[[], None]]]],
    ) -> None:
        """Render ``(key, label, tone, on_clear)`` chips; hides cleanly when empty."""
        container = getattr(self, "_container", self)
        existing_pool: dict[str, list[QtWidgets.QPushButton]] = {}
        for button in self._chips:
            btn_key = str(button.property("_chipKey") or "")
            existing_pool.setdefault(btn_key, []).append(button)

        next_chips: List[QtWidgets.QPushButton] = []
        keys: List[str] = []
        reused_ids: set[int] = set()

        for key, label, tone, on_clear in specs:
            text = str(label or "").strip()
            if not text:
                continue
            key_str = str(key)
            keys.append(key_str)
            removable = callable(on_clear)
            display_text = f"{text}  ×" if removable else text
            tone_str = str(tone or "info")

            candidates = existing_pool.get(key_str)
            if candidates:
                btn = candidates.pop(0)
                reused_ids.add(id(btn))
            else:
                btn = QtWidgets.QPushButton(display_text, container)
                btn.setAutoDefault(False)
                btn.setProperty("role", "modeChip")
                btn.setProperty("_chipKey", key_str)
                btn.setProperty("tone", tone_str)
                btn.setSizePolicy(
                    QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed
                )
                btn.installEventFilter(self)
                btn.clicked.connect(
                    lambda _checked=False, b=btn: self._invoke_chip(b)
                )

            if btn.text() != display_text:
                btn.setText(display_text)
            if btn.property("tone") != tone_str:
                btn.setProperty("tone", tone_str)
                style = btn.style()
                if style is not None:
                    style.unpolish(btn)
                    style.polish(btn)
            cursor = (
                QtCore.Qt.PointingHandCursor if removable else QtCore.Qt.ArrowCursor
            )
            if btn.cursor().shape() != cursor:
                btn.setCursor(cursor)
            btn.setAccessibleName(f"Active mode: {text}")
            btn.setToolTip(f"Click to clear {text}" if removable else "")
            btn._chip_callback = on_clear if removable else None
            if btn.isEnabled() != removable:
                btn.setEnabled(removable)
            next_chips.append(btn)

        for leftover_list in existing_pool.values():
            for stale_btn in leftover_list:
                stale_btn._chip_callback = None
                stale_btn.hide()
                self._layout.removeWidget(stale_btn)
                stale_btn.deleteLater()

        for idx, btn in enumerate(next_chips):
            item = self._layout.itemAt(idx)
            if item is not None and item.widget() is btn:
                continue
            if id(btn) in reused_ids:
                self._layout.removeWidget(btn)
            self._layout.insertWidget(idx, btn)
            if not btn.isVisibleTo(container):
                btn.show()

        self._chips = next_chips
        self._chip_keys = tuple(keys)
        visible = bool(self._chips)
        self.setVisible(visible)
        if visible:
            self._sync_scroll_height()


class InlineJumpBadge(QtWidgets.QWidget):
    """Clickable ``current / total`` indicator switching in-place to a jump input."""

    jumpRequested = QtCore.Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._current = 0
        self._total = 0
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._stack = QtWidgets.QStackedWidget(self)
        self.button = QtWidgets.QPushButton("0 / 0", self._stack)
        self.button.setAutoDefault(False)
        self.button.setProperty("role", "jumpBadge")
        self.button.setCursor(QtCore.Qt.PointingHandCursor)
        self.button.setToolTip("Click to jump directly to a candidate number")
        self.button.setAccessibleName("Current candidate position")
        self.button.clicked.connect(self.begin_edit)

        self.editor = QtWidgets.QLineEdit(self._stack)
        self.editor.setProperty("role", "jumpInput")
        self.editor.setPlaceholderText("#")
        self.editor.setFixedWidth(78)
        self.editor.setAccessibleName("Jump to candidate number")
        self.editor.textChanged.connect(self._validate_text)
        self.editor.returnPressed.connect(self._commit_edit)
        self.editor.installEventFilter(self)

        self._stack.addWidget(self.button)
        self._stack.addWidget(self.editor)
        layout.addWidget(self._stack)
        self.set_position(0, 0)

    def set_position(self, current: int, total: int) -> None:
        self._total = max(0, int(total))
        self._current = max(0, min(self._total, int(current)))
        if self._total <= 0:
            self.button.setText("0 / 0")
            self.button.setEnabled(False)
            if self._stack.currentWidget() is self.editor:
                self.cancel_edit()
        else:
            self.button.setText(f"{self._current} / {self._total}")
            self.button.setEnabled(True)

    def begin_edit(self) -> None:
        if self._total <= 0:
            return
        self.editor.blockSignals(True)
        self.editor.setText(str(self._current or 1))
        self.editor.blockSignals(False)
        set_inline_validity(self.editor, True)
        self._stack.setCurrentWidget(self.editor)
        self.editor.setFocus()
        self.editor.selectAll()

    def cancel_edit(self) -> None:
        set_inline_validity(self.editor, True)
        self._stack.setCurrentWidget(self.button)

    def _parse_value(self, text: str) -> Optional[int]:
        raw = str(text or "").strip()
        if not raw or not (raw.isascii() and raw.isdigit()):
            return None
        try:
            val = int(raw)
        except ValueError:
            return None
        if 1 <= val <= self._total:
            return val
        return None

    def _validate_text(self, text: str) -> None:
        if self._total <= 0:
            set_inline_validity(self.editor, True)
            return
        parsed = self._parse_value(text)
        if parsed is None:
            set_inline_validity(
                self.editor, False, f"Enter a candidate number between 1 and {self._total}"
            )
        else:
            set_inline_validity(self.editor, True)

    def _commit_edit(self) -> None:
        parsed = self._parse_value(self.editor.text())
        if parsed is None:
            self._validate_text(self.editor.text())
            return
        self.cancel_edit()
        self.jumpRequested.emit(parsed)

    def eventFilter(self, obj, event):
        if obj is self.editor:
            if event.type() == QtCore.QEvent.KeyPress:
                if event.key() == QtCore.Qt.Key_Escape:
                    self.cancel_edit()
                    return True
            elif event.type() == QtCore.QEvent.FocusOut:
                self.cancel_edit()
        return super().eventFilter(obj, event)


class ShortcutCheatSheetDialog(QtWidgets.QDialog):
    """Non-modal keyboard shortcut cheat sheet (never blocks PyMOL 3D viewport)."""

    def __init__(
        self,
        sections: Iterable[Tuple[str, Sequence[Tuple[str, str]]]],
        parent=None,
        *,
        title: str = "Keyboard Shortcuts",
    ):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(False)
        self.resize(420, 360)
        apply_style(self, "shortcutCheatSheet")

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(SPACING["sm"])

        heading = QtWidgets.QLabel(title, self)
        heading.setProperty("role", "title")
        root.addWidget(heading)

        subtitle = QtWidgets.QLabel(
            "Modeless reference — you can keep rotating structures in PyMOL while reading.",
            self,
        )
        subtitle.setProperty("role", "muted")
        subtitle.setWordWrap(True)
        root.addWidget(subtitle)

        scroll = QtWidgets.QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        body = QtWidgets.QWidget(scroll)
        body_layout = QtWidgets.QVBoxLayout(body)
        body_layout.setContentsMargins(0, 4, 4, 4)
        body_layout.setSpacing(SPACING["md"])

        for section_title, rows in sections:
            group = QtWidgets.QGroupBox(section_title, body)
            grid = QtWidgets.QGridLayout(group)
            grid.setContentsMargins(8, 6, 8, 6)
            grid.setHorizontalSpacing(14)
            grid.setVerticalSpacing(6)
            for row_idx, (keys, desc) in enumerate(rows):
                key_label = QtWidgets.QLabel(keys, group)
                key_label.setProperty("role", "scopeBadge")
                key_label.setProperty("tone", "object")
                desc_label = QtWidgets.QLabel(desc, group)
                desc_label.setWordWrap(True)
                grid.addWidget(key_label, row_idx, 0, QtCore.Qt.AlignLeft)
                grid.addWidget(desc_label, row_idx, 1)
            grid.setColumnStretch(1, 1)
            body_layout.addWidget(group)
        body_layout.addStretch(1)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        footer = QtWidgets.QHBoxLayout()
        footer.addStretch(1)
        close_btn = QtWidgets.QPushButton("Close", self)
        close_btn.setProperty("role", "quiet")
        close_btn.clicked.connect(self.close)
        footer.addWidget(close_btn)
        root.addLayout(footer)

    def keyPressEvent(self, event) -> None:
        if event.key() in (QtCore.Qt.Key_Escape, QtCore.Qt.Key_Question):
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)


__all__ = [
    "ActiveModeChipBar",
    "InlineJumpBadge",
    "ShortcutCheatSheetDialog",
]
