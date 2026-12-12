"""Direct manipulation of Studio chain tracks, using logical Qt coordinates."""

from __future__ import annotations

from itertools import groupby

from pymol.Qt import QtCore, QtGui, QtWidgets

from pymolplugins.ui.interactions import install_wheel_guard
from pymolplugins.ui.panel_style import thin_scrollbars
from pymolplugins.ui.tokens import FONT_SIZE_PT, SPACING, get_theme

from .contig_model import (
    ChainTrack,
    build_chain_tracks,
    build_delete_segment_ops,
    build_insert_segment_for_range_ops,
    build_range_flag_ops,
    build_range_role_ops,
    build_resize_segment_ops,
    range_indices,
)
from .editors import _SEGMENT_CHAIN_TYPES
from .recipes import build_ligand_binder_ops, build_motif_scaffold_ops, build_replace_with_segment_ops
from .ui import CompactLabel, Signal, chip_button

_ROLES = {"fixed": "固定", "backbone": "骨架", "keep_seq": "序列", "free": "自由"}
_FLAGS = {"hotspot": "热点", "index": "无索引"}
_ACTIONS = {"replace": "替换为片段", "before": "N端+片段", "after": "C端+片段", "motif": "Motif 支架化"}
_ROLE_TITLES = {"fixed": "固定全部", "backbone": "仅固定骨架", "keep_seq": "仅固定序列", "free": "自由重设计"}
_PADDING = SPACING["sm"]


def _clamp(value, low, high):
    return min(high, max(low, value))


def _row():
    layout = QtWidgets.QHBoxLayout()
    layout.setSpacing(SPACING["xs"])
    return layout


def _caption(painter):
    font = painter.font()
    font.setPointSize(FONT_SIZE_PT["caption"])
    painter.setFont(font)


class DualRangeSlider(QtWidgets.QWidget):
    """Two inclusive handles with direct track jumps and bounded window panning."""

    rangeChanged = Signal(int, int)
    rangeCommitted = Signal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.minimum, self.maximum = 0, 100
        self.low, self.high = 0, 100
        self._drag = self._hover = None
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self.setMouseTracking(True)
        self.setMinimumSize(64, 26)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)

    def sizeHint(self):
        return QtCore.QSize(180, 28)

    def setRange(self, minimum, maximum):
        self.minimum = int(minimum)
        self.maximum = max(self.minimum, int(maximum))
        self.setValues(self.low, self.high)
        self.update()

    def values(self):
        return self.low, self.high

    def setValues(self, low, high):
        low, high = sorted((int(low), int(high)))
        low = _clamp(low, self.minimum, self.maximum)
        high = _clamp(high, self.minimum, self.maximum)
        if (low, high) != self.values():
            self.low, self.high = low, high
            self.update()
            self.rangeChanged.emit(low, high)

    def position(self, value):
        span = self.maximum - self.minimum
        if not span:
            return self.width() // 2
        return 10 + round((value - self.minimum) * (self.width() - 20) / span)

    def _value(self, x):
        fraction = (x - 10) / max(1, self.width() - 20)
        return self.minimum + round(fraction * (self.maximum - self.minimum))

    def _hit(self, x):
        left, right = self.position(self.low), self.position(self.high)
        if left == right:
            if abs(x - left) <= 2:
                return "both"
            return "low" if x < left else "high"
        margin = min(8, (right - left) // 3)
        if left + margin < x < right - margin:
            return "pan"
        return "low" if abs(x - left) <= abs(x - right) else "high"

    def _move(self, x):
        if x == self._press_x and self._on_handle:
            self.setValues(self._start_low, self._start_high)
            return
        if self._drag == "both":
            if x == self._press_x:
                return
            self._drag = "low" if x < self._press_x else "high"
        if self._drag == "pan":
            delta = self._value(x) - self._value(self._press_x)
            delta = _clamp(delta, self.minimum - self._start_low, self.maximum - self._start_high)
            self.setValues(self._start_low + delta, self._start_high + delta)
        elif self._drag == "low":
            self.setValues(min(self.high, self._value(x - self._offset)), self.high)
        else:
            self.setValues(self.low, max(self.low, self._value(x - self._offset)))

    def mousePressEvent(self, event):
        if event.button() != QtCore.Qt.LeftButton:
            return
        x = self._press_x = event.pos().x()
        self._start_low, self._start_high = self.values()
        self._drag = self._hit(x)
        offset = x - self.position(self.low if self._drag == "low" else self.high)
        self._on_handle = abs(offset) <= 8
        self._offset = offset if self._on_handle else 0
        self._move(x)
        self.update()

    def mouseMoveEvent(self, event):
        x = event.pos().x()
        if self._drag:
            self._move(x)
        else:
            self._hover = self._hit(x)
            self.update()

    def mouseReleaseEvent(self, event):
        if self._drag and event.button() == QtCore.Qt.LeftButton:
            self._move(event.pos().x())
            self._drag = None
            self._hover = self._hit(event.pos().x())
            self.update()
            self.rangeCommitted.emit(self.low, self.high)

    def leaveEvent(self, event):
        self._hover = None
        self.update()

    def paintEvent(self, event):
        theme = get_theme()
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        y = self.height() // 2
        left, right = self.position(self.low), self.position(self.high)
        active = self._drag or self._hover
        accent = QtGui.QColor(theme.text_accent if self.isEnabled() else theme.text_disabled)
        painter.setPen(QtGui.QPen(QtGui.QColor(theme.border_default), 4, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
        painter.drawLine(10, y, self.width() - 10, y)
        painter.setPen(QtGui.QPen(accent, 6 if active == "pan" else 4))
        painter.drawLine(left, y, right, y)
        for handle, x in (("low", left), ("high", right)):
            center = QtCore.QPoint(x, y)
            if active in (handle, "both", "pan"):
                painter.setPen(QtCore.Qt.NoPen)
                painter.setBrush(QtGui.QColor(theme.surface_selection_bg))
                painter.drawEllipse(center, 10, 10)
            painter.setBrush(QtGui.QColor(theme.surface_canvas))
            painter.setPen(QtGui.QPen(accent, 3 if self._drag == handle else 2))
            painter.drawEllipse(center, 6, 6)


class _ResidueSpin(QtWidgets.QSpinBox):
    """Step in chain order but display and accept the actual author residue IDs."""

    def __init__(self):
        self.labels = ()
        self.positions = {}
        super().__init__()

    def set_labels(self, labels, positions):
        self.labels = labels
        self.positions = positions
        self.lineEdit().setText(self.prefix() + self.textFromValue(self.value()))

    def textFromValue(self, value):
        if 1 <= value <= len(self.labels):
            return self.labels[value - 1]
        return str(value)

    def _label(self, text):
        return text.removeprefix(self.prefix()).strip()

    def valueFromText(self, text):
        if not self.labels:
            return super().valueFromText(text)
        return self.positions.get(self._label(text), self.value())

    def validate(self, text, pos):
        if not self.labels:
            return super().validate(text, pos)
        index = self.positions.get(self._label(text), 0)
        valid = self.minimum() <= index <= self.maximum()
        state = QtGui.QValidator.Acceptable if valid else QtGui.QValidator.Intermediate
        return state, text, pos


class _RangeInputs(QtWidgets.QWidget):
    """A single source of values for the slider and the two numeric editors."""

    def __init__(self, left, right, compact=False, spin=QtWidgets.QSpinBox):
        super().__init__()
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(_PADDING)
        self.slider = DualRangeSlider()
        self.low, self.high = spin(), spin()
        for editor, name in ((self.low, left), (self.high, right)):
            editor.setPrefix("" if compact else name + " ")
            editor.setAccessibleName(name)
            editor.setToolTip(name)
            editor.setKeyboardTracking(False)
            editor.valueChanged.connect(self._from_editor)
            editor.editingFinished.connect(self._commit)
        layout.addWidget(self.low)
        layout.addWidget(self.slider, 1)
        layout.addWidget(self.high)
        self.slider.rangeChanged.connect(self._sync)

    def reset(self, low, high, limit, *, length=False, digits=0):
        self._length = length
        self._limit = max(1, limit)
        for editor in (self.low, self.high):
            text = editor.prefix() + "0" * max(digits, len(str(self._limit)))
            editor.setFixedWidth(editor.fontMetrics().horizontalAdvance(text) + 30)
        with QtCore.QSignalBlocker(self.slider):
            self.slider.setRange(1, self._scale(high))
            self.slider.setValues(low, high)
        self._sync(*self.slider.values())

    def _scale(self, high):
        # Keep short segments easy to adjust. Numeric entry can extend the scale.
        return min(self._limit, max(50, high * 2)) if self._length else self._limit

    def _from_editor(self):
        low, high = self.low.value(), self.high.value()
        if high > self.slider.maximum:
            self.slider.setRange(1, self._scale(high))
        self.slider.setValues(low, high)

    def _sync(self, low, high):
        with QtCore.QSignalBlocker(self.low), QtCore.QSignalBlocker(self.high):
            self.low.setRange(1, high)
            self.high.setRange(low, self._limit)
            self.low.setValue(low)
            self.high.setValue(high)

    def _commit(self):
        self.slider.rangeCommitted.emit(*self.slider.values())


def _hatch(painter, rect, color):
    painter.save()
    painter.setClipRect(rect)
    painter.setPen(QtGui.QPen(color, 1.3))
    height = rect.height()
    for x in range(rect.left() - height, rect.right() + 1, 6):
        painter.drawLine(x, rect.bottom(), x + height, rect.top())
    painter.restore()


def _free_box(painter, rect, theme):
    painter.setPen(QtGui.QPen(QtGui.QColor(theme.contig_free), 1, QtCore.Qt.DashLine))
    painter.setBrush(QtGui.QColor(theme.surface_subtle))
    painter.drawRoundedRect(rect, 3, 3)


class _Legend(QtWidgets.QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(26)
        self.setToolTip("斜纹表示无索引，顶部圆点表示热点。拖动色块可刷选残基。")

    def paintEvent(self, event):
        theme = get_theme()
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        _caption(painter)
        items = {**_ROLES, **_FLAGS, "segment": "片段"}
        metrics = painter.fontMetrics()
        if sum(metrics.horizontalAdvance(v) + 19 for v in items.values()) > self.width():
            del items["index"]
        total = sum(metrics.horizontalAdvance(v) + 14 for v in items.values())
        gap = min(16, (self.width() - total - 2) // (len(items) - 1))
        x = 1
        for key, label in items.items():
            rect = QtCore.QRect(x, (self.height() - 10) // 2, 10, 10)
            painter.setPen(QtCore.Qt.NoPen)
            if key == "free":
                _free_box(painter, rect, theme)
            elif key == "index":
                _hatch(painter, rect, QtGui.QColor(theme.text_secondary))
            else:
                painter.setBrush(QtGui.QColor(getattr(theme, "contig_" + key)))
                if key == "hotspot":
                    painter.drawEllipse(rect)
                else:
                    painter.drawRoundedRect(rect, 4 if key == "segment" else 2, 2)
            painter.setPen(QtGui.QColor(theme.text_secondary))
            width = metrics.horizontalAdvance(label)
            painter.drawText(QtCore.QRect(x + 14, 0, width + 1, self.height()), QtCore.Qt.AlignCenter, label)
            x += width + 14 + gap


def _block_label(block):
    if block.kind == "segment":
        extra = "·已展" if block.realized_length else ""
        return f"⟨{block.minimum}–{block.maximum}{extra}⟩"
    if block.kind == "ligand":
        pose = "固定姿态" if block.pose_fixed else "自由姿态"
        return f"{block.res_id}  ·  {pose}"
    if block.start_resi == block.end_resi:
        return block.start_resi
    return f"{block.start_resi}–{block.end_resi}"


def _tooltip(block):
    title = f"链 {block.chain_id or '∅'}"
    if block.kind == "polymer":
        parts = [title, f"残基 {_block_label(block)}（{block.residue_count}）", _ROLE_TITLES[block.role]]
        if block.has_hotspot:
            parts.append("含热点")
        if block.has_unindexed:
            parts.append("含无索引残基")
        return " · ".join(parts)
    if block.kind == "segment":
        state = f" · 已展开 {block.realized_length}" if block.realized_length else ""
        return f"{title} · 可变片段 {block.minimum}–{block.maximum}{state}"
    return f"{title} · {block.res_name} {_block_label(block)} · {len(block.atom_indices)} 原子"


def _span(rect, block, start, end):
    step = rect.width() / block.residue_count
    left = round((start - block.start_pos) * step)
    right = round((end - block.start_pos + 1) * step)
    return QtCore.QRect(rect.x() + left, rect.y(), max(1, right - left), rect.height())


def _paint_block(painter, rect, block, theme):
    key = block.role or block.kind
    color = QtGui.QColor(getattr(theme, "contig_" + key))
    if key == "free":
        _free_box(painter, rect.adjusted(0, 0, -1, -1), theme)
        painter.setPen(color)
    elif key == "ligand" and not block.pose_fixed:
        painter.setPen(QtGui.QPen(color, 1.5))
        painter.setBrush(QtGui.QColor(theme.surface_canvas))
        radius = rect.height() / 2
        painter.drawRoundedRect(QtCore.QRectF(rect.adjusted(1, 1, -1, -1)), radius, radius)
    else:
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(color)
        radius = rect.height() / 2 if block.kind != "polymer" else 3
        painter.drawRoundedRect(QtCore.QRectF(rect), radius, radius)
        painter.setPen(QtGui.QColor(theme.surface_canvas))
    label = _block_label(block)
    if painter.fontMetrics().horizontalAdvance(label) + 5 <= rect.width():
        painter.drawText(rect, QtCore.Qt.AlignCenter, label)


def _paint_marks(painter, rect, track, block, theme):
    if not (block.has_hotspot or block.has_unindexed):
        return
    residues = track.residues[block.start_pos:block.end_pos + 1]
    for state, group in groupby(residues, key=lambda r: (r.hotspot, r.unindexed)):
        run = list(group)
        region = _span(rect, block, run[0].pos, run[-1].pos)
        if state[1]:
            stripe = QtCore.QRect(region.left(), rect.bottom() + 2, max(5, region.width()), 5)
            _hatch(painter, stripe, QtGui.QColor(theme.text_secondary))
        if state[0]:
            painter.setBrush(QtGui.QColor(theme.contig_hotspot))
            painter.setPen(QtGui.QPen(QtGui.QColor(theme.surface_canvas), 1.5))
            width = max(9, region.width())
            dot = QtCore.QRect(region.center().x() - width // 2, rect.top() - 6, width, 9)
            painter.drawRoundedRect(dot, 4.5, 4.5)


class ChainTrackRow(QtWidgets.QWidget):
    """The same rectangles drive painting, hit testing and brush endpoints."""

    rangeChanged = Signal(int, int)
    rangeCommitted = Signal(int, int)
    blockClicked = Signal(object)

    def __init__(self, track: ChainTrack, parent=None):
        super().__init__(parent)
        self.track = track
        self._pressed = self._hover = None
        self._selection = ()
        self._active = None
        self.setMouseTracking(True)
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self.setAccessibleName(f"链 {track.chain_id} · {track.summary_text}")
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)

    def _metrics(self):
        font = self.font()
        font.setPointSize(FONT_SIZE_PT["caption"])
        return QtGui.QFontMetrics(font)

    def _widths(self):
        fm = self._metrics()
        return [10 if block.kind == "polymer" else fm.horizontalAdvance(_block_label(block)) + 22
                for block in self.track.blocks]

    def _origin(self):
        return self._metrics().horizontalAdvance("A · 999 aa") + 23

    def minimumSizeHint(self):
        return QtCore.QSize(self._origin() + sum(self._widths()) + len(self.track.blocks) * 3 + 6,
                            self._metrics().height() + 23)

    def sizeHint(self):
        return self.minimumSizeHint()

    def block_rects(self):
        """Return logical paint rectangles in track order, reserving tappable pills."""
        x = self._origin()
        widths = self._widths()
        space = self.width() - x - 6 - 3 * (len(widths) - 1)
        extra = max(0, space - sum(widths))
        height = self.height() - 18
        rects = []
        count = self.track.total_residues or 1
        for block, width in zip(self.track.blocks, widths):
            if block.kind == "polymer":
                width += round(extra * (block.end_pos + 1) / count) - round(extra * block.start_pos / count)
            rects.append(QtCore.QRect(x, 11, width, height))
            x += width + 3
        return rects

    def highlight(self, ranges=(), active=None):
        self._selection = ranges
        self._active = active
        self.update()

    def _hit(self, x):
        rects = self.block_rects()
        for block, rect in zip(self.track.blocks, rects):
            if rect.left() - 1 <= x <= rect.right() + 1:
                return block, rect
        return None, None

    def _pos(self, x):
        for block, rect in zip(self.track.blocks, self.block_rects()):
            if block.kind == "polymer" and x <= rect.right():
                unit = int((x - rect.left()) * block.residue_count / rect.width())
                return block.start_pos + max(0, unit)
        return self.track.total_residues - 1

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            self._press_x = event.pos().x()
            self._pressed, _ = self._hit(self._press_x)
            self._brushing = False

    def _brush(self, x):
        if not self._pressed or self._pressed.kind != "polymer":
            return None
        if abs(x - self._press_x) >= 3:
            self._brushing = True
        if self._brushing:
            return sorted((self._pos(self._press_x), self._pos(x)))
        return None

    def mouseMoveEvent(self, event):
        x = event.pos().x()
        span = self._brush(x)
        if span:
            self.rangeChanged.emit(*span)
            return
        block, _ = self._hit(x)
        if block is not self._hover:
            self._hover = block
            self.setToolTip(_tooltip(block) if block else self.accessibleName())
            self.update()

    def leaveEvent(self, event):
        self._hover = None
        self.update()

    def mouseReleaseEvent(self, event):
        if event.button() != QtCore.Qt.LeftButton:
            return
        x = event.pos().x()
        span = self._brush(x)
        block, self._pressed = self._pressed, None
        if span:
            self.rangeCommitted.emit(*span)
        elif block is not None and block is self._hit(x)[0]:
            if block.kind == "polymer":
                self.rangeCommitted.emit(block.start_pos, block.end_pos)
            else:
                self.blockClicked.emit(block)
        elif x < self._origin() and self._press_x < self._origin() and self.track.residues:
            self.rangeCommitted.emit(0, self.track.total_residues - 1)

    def _outline(self, painter, rect, color, width=2):
        painter.setBrush(QtCore.Qt.NoBrush)
        painter.setPen(QtGui.QPen(color, width))
        painter.drawRoundedRect(rect.adjusted(-2, -3, 1, 2), 5, 5)

    def _selection_rects(self, rects):
        for start, end in self._selection:
            region = QtCore.QRect()
            for block, rect in zip(self.track.blocks, rects):
                if block.kind != "polymer":
                    if not region.isNull():
                        yield region
                        region = QtCore.QRect()
                    continue
                lo, hi = max(start, block.start_pos), min(end, block.end_pos)
                if lo <= hi:
                    region = region.united(_span(rect, block, lo, hi))
            if not region.isNull():
                yield region

    def paintEvent(self, event):
        theme = get_theme()
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        _caption(painter)
        active = self._active is not None or self._selection
        if active:
            painter.fillRect(self.rect(), QtGui.QColor(theme.surface_selected))
        painter.setPen(QtGui.QColor(theme.text_selected if active else theme.text_secondary))
        label = f"{self.track.chain_id or '∅'} · {self.track.summary_text}"
        text_rect = QtCore.QRect(6, 2, self._origin() - 11, self.height())
        label = painter.fontMetrics().elidedText(label, QtCore.Qt.ElideRight, text_rect.width())
        painter.drawText(text_rect, QtCore.Qt.AlignVCenter | QtCore.Qt.AlignLeft, label)
        focus = QtGui.QColor(theme.text_primary)
        rects = self.block_rects()
        for block, rect in zip(self.track.blocks, rects):
            _paint_block(painter, rect, block, theme)
            if block is self._active:
                self._outline(painter, rect, focus)
            elif block is self._hover and not self._pressed:
                self._outline(painter, rect, QtGui.QColor(theme.accent_focus), 1)
        for rect in self._selection_rects(rects):
            self._outline(painter, rect, focus)
        for block, rect in zip(self.track.blocks, rects):
            if block.kind == "polymer":
                _paint_marks(painter, rect, self.track, block, theme)


def _types():
    box = QtWidgets.QComboBox()
    box.setAccessibleName("链类型")
    for label, value in _SEGMENT_CHAIN_TYPES:
        box.addItem(label, value)
    box.setFixedWidth(box.fontMetrics().horizontalAdvance("D-蛋白") + 40)
    return box


def _action(label, callback, role="chip"):
    button = chip_button(label, callback)
    button.setProperty("role", role)
    return button


def _context_header(layout, callback):
    header = _row()
    label = CompactLabel()
    label.setProperty("role", "contextTitle")
    back = _action("← 返回残基", callback, "actionLink")
    header.addWidget(label, 1)
    header.addWidget(back)
    layout.addLayout(header)
    return label, back


def _column(widget):
    layout = QtWidgets.QVBoxLayout(widget)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(6)
    return layout


def _supported(specs, key):
    if specs is None:
        return True
    spec = specs.get(key)
    return bool(spec and spec.get("visible") is not False)


class _RangeInspector(QtWidgets.QWidget):
    actionRequested = Signal(str)
    selectAll = Signal()

    def __init__(self):
        super().__init__()
        body = _column(self)
        self.title, self.back = _context_header(body, self._back)
        self.inputs = _RangeInputs("起", "止", spin=_ResidueSpin)
        self._track = None
        body.addWidget(self.inputs)
        self.buttons = {}
        row = _row()
        for key, name in {**_ROLES, **_FLAGS}.items():
            if key == "hotspot":
                row.addSpacing(6)
            btn = chip_button(name, checkable=True, tooltip=_ROLE_TITLES.get(key, name))
            btn.setProperty("track", key)
            btn.clicked.connect(lambda checked, k=key: self._click_role(k))
            self.buttons[key] = btn
            row.addWidget(btn, 1)
        body.addLayout(row)
        self.actions = {}
        self.bottom = QtWidgets.QStackedWidget()
        actions = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(actions)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SPACING["xs"])
        for key, name in _ACTIONS.items():
            btn = _action(name, lambda checked, k=key: self.open_insert(k))
            self.actions[key] = btn
            row.addWidget(btn, 1)
        self.bottom.addWidget(actions)
        self._build_insert()
        body.addWidget(self.bottom)
        self.position = None

    def _build_insert(self):
        insert = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(insert)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SPACING["xs"])
        self.length = _RangeInputs("最小", "最大", compact=True)
        self.chain_type = _types()
        self.motif_notice = CompactLabel("保留选区，替换同链其余残基")
        self.confirm = _action("应用", lambda: self.actionRequested.emit(self.position), "primary")
        row.addWidget(self.length, 1)
        row.addWidget(self.chain_type)
        row.addWidget(self.motif_notice, 1)
        row.addWidget(self.confirm)
        self.bottom.addWidget(insert)

    def _back(self):
        if self.position:
            self.open_insert(None)
        else:
            self.selectAll.emit()

    def _click_role(self, key):
        # The server response owns checked states, including rejected edits.
        button = self.buttons[key]
        button.setChecked(not button.isChecked())
        self.actionRequested.emit(key)

    def open_insert(self, position):
        self.position = position
        self.bottom.setCurrentIndex(int(bool(position)))
        self.back.setText("取消" if position else "全选链")
        if position:
            motif = position == "motif"
            self.motif_notice.setVisible(motif)
            self.length.setVisible(not motif)
            self.chain_type.setVisible(not motif)
            self.confirm.setText({"replace": "替换", "before": "N 端插入", "after": "C 端插入",
                                  "motif": "构建支架", "new_chain": "新增链"}[position])
            self.chain_type.setCurrentIndex(0)
            self.length.reset(10, 20, 10000, length=True)
        self._update_title()

    def _update_title(self):
        suffix = _ACTIONS.get(self.position, "新设计链" if self.position else "")
        self.title.setText(f"{self._span_text}  ·  {suffix}" if suffix else self._summary)

    def display(self, track, start, end, specs):
        if self._track is not track:
            self._track = track
            labels = tuple(r.display_label for r in track.residues)
            positions = {label: i for i, label in enumerate(labels, 1)}
            if len(positions) != len(labels) or "" in positions:
                labels, positions = (), {}
            self._digits = max(map(len, labels), default=1)
            for editor in (self.inputs.low, self.inputs.high):
                with QtCore.QSignalBlocker(editor):
                    editor.set_labels(labels, positions)
        selected = track.residues[start:end + 1]
        labels = selected[0].display_label, selected[-1].display_label
        span = labels[0] if start == end else "–".join(labels)
        roles = {u.role for u in selected}
        mixed = " · 混合" if len(roles) > 1 else ""
        self._span_text = f"链 {track.chain_id or '∅'}  ·  {span}"
        self._summary = f"{self._span_text}  ·  {len(selected)} 残基{mixed}"
        self.inputs.reset(start + 1, end + 1, track.total_residues, digits=self._digits)
        self.back.setText("取消" if self.position else "全选链")
        self._update_title()
        for key, btn in self.buttons.items():
            if key in _ROLES:
                btn.setChecked(roles == {key})
                btn.setEnabled(any(_supported(specs, k) for k in ("coordinate", "sequence")))
            else:
                flags = {u.hotspot if key == "hotspot" else u.unindexed for u in selected}
                btn.setChecked(flags == {True})
                btn.setEnabled(_supported(specs, key))
                partial = "true" if len(flags) > 1 else "false"
                if btn.property("partial") != partial:
                    btn.setProperty("partial", partial)
                    btn.style().unpolish(btn)
                    btn.style().polish(btn)
                btn.setToolTip(_FLAGS[key] + (" · 部分残基已启用" if len(flags) > 1 else ""))


class _BlockInspector(QtWidgets.QWidget):
    actionRequested = Signal(str)
    returnRequested = Signal()

    def __init__(self):
        super().__init__()
        layout = _column(self)
        self.title, self.back = _context_header(layout, lambda: self.returnRequested.emit())
        self.options = _row()
        self.caption = CompactLabel("片段长度")
        self.caption.setProperty("role", "muted")
        self.fixed = chip_button("固定姿态", lambda: self._pose(True), checkable=True)
        self.free = chip_button("自由姿态", lambda: self._pose(False), checkable=True)
        self.chain_type = _types()
        self.options.addWidget(self.fixed)
        self.options.addWidget(self.free)
        self.options.addWidget(self.caption, 1)
        self.options.addWidget(self.chain_type)
        layout.addLayout(self.options)
        self.length = _RangeInputs("最小", "最大")
        layout.addWidget(self.length)
        row = _row()
        self.apply = _action("更新长度", lambda: self.actionRequested.emit(self._action), "primary")
        self.toggle = _action("展开全部", lambda: self.actionRequested.emit("toggle"))
        self.remove = _action("删除片段", lambda: self.actionRequested.emit("delete"), "danger")
        for btn in (self.apply, self.toggle, self.remove):
            row.addWidget(btn, 1)
        layout.addLayout(row)

    def _pose(self, fixed):
        self.fixed.setChecked(self._pose_fixed)
        self.free.setChecked(not self._pose_fixed)
        self.actionRequested.emit("fix_pose" if fixed else "free_pose")

    def display(self, block, can_return, specs):
        ligand = block is not None and block.kind == "ligand"
        segment = block is not None and block.kind == "segment"
        self.back.setVisible(can_return)
        self.fixed.setVisible(ligand)
        self.free.setVisible(ligand)
        self.remove.setVisible(segment)
        self.toggle.setVisible(segment)
        self.chain_type.clear()
        for text, value in _SEGMENT_CHAIN_TYPES:
            if not ligand or value.startswith("polypeptide"):
                self.chain_type.addItem(text, value)
        self.caption.setText("结合蛋白长度" if ligand else "片段长度")
        if segment:
            self._action = "resize"
            unit = "aa" if block.chain_type.startswith("polypeptide") else "nt"
            self.title.setText(f"链 {block.chain_id}  ·  可变片段 {block.minimum}–{block.maximum} {unit}")
            self.length.reset(block.minimum, block.maximum, 10000, length=True)
            self.chain_type.setCurrentIndex(max(0, self.chain_type.findData(block.chain_type)))
            self.toggle.setText("折叠全部" if block.realized_length else "展开全部")
            self.toggle.setToolTip("对结构内全部可变片段生效")
            self.apply.setText("更新长度")
        elif ligand:
            self._action = "ligand"
            self.title.setText(f"配体 {block.res_name} {block.res_id}  ·  链 {block.chain_id}")
            self._pose_fixed = block.pose_fixed
            self.fixed.setChecked(block.pose_fixed)
            self.free.setChecked(not block.pose_fixed)
            self.fixed.setEnabled(_supported(specs, "coordinate"))
            self.free.setEnabled(_supported(specs, "coordinate"))
            self.length.reset(100, 150, 5000, length=True)
            self.apply.setText("围绕配体设计")
            self.apply.setToolTip("为当前配体添加一条结合蛋白链，保留已有结构")
        else:
            self._action = "new_chain"
            self.title.setText("新设计链")
            self.length.reset(10, 20, 10000, length=True)
            self.apply.setText("添加设计链")


class _TrackList(QtWidgets.QScrollArea):
    def __init__(self):
        super().__init__()
        self.setObjectName("contigScroll")
        self.setWidgetResizable(True)
        self.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.rows = []
        self.verticalScrollBar().setSingleStep(16)
        thin_scrollbars(self)

    def populate(self, tracks, on_range, on_block):
        previous = self.verticalScrollBar().value()
        content = QtWidgets.QWidget()
        content.setObjectName("contigTracks")
        body = _column(content)
        body.setSpacing(0)
        body.setSizeConstraint(QtWidgets.QLayout.SetMinAndMaxSize)
        self.rows = []
        for track in tracks:
            row = ChainTrackRow(track)
            row.rangeChanged.connect(lambda a, b, t=track: on_range(t, a, b, False))
            row.rangeCommitted.connect(lambda a, b, t=track: on_range(t, a, b, True))
            row.blockClicked.connect(lambda block, t=track: on_block(t, block))
            body.addWidget(row)
            self.rows.append(row)
        body.addStretch()
        self.setWidget(content)
        self._fit()
        self.verticalScrollBar().setValue(previous)

    def _fit(self):
        height = sum(row.sizeHint().height() for row in self.rows[:5])
        if self.widget() and self.widget().minimumSizeHint().width() > self.viewport().width():
            height += self.horizontalScrollBar().sizeHint().height()
        if self.height() != height:
            self.setFixedHeight(height)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def select(self, track, start, end, block):
        for row in self.rows:
            if row.track is track:
                row.highlight(((start, end),) if block is None else (), block)
                self.ensureWidgetVisible(row, 0, 0)
            else:
                row.highlight()


def _operations(board, action):
    """Construct requests from the displayed revision, never a stale PyMOL selection."""
    track, block = board.active_track, board.active_block
    span = track, board.start_pos, board.end_pos
    rev, specs = board.revision, board.specs
    if action in _ROLES:
        return build_range_role_ops(*span, action, rev, specs), f"已设置为{_ROLE_TITLES[action]}"
    if action in _FLAGS:
        enable = not board.polymer.buttons[action].isChecked()
        label = ("已标记" if enable else "已取消") + _FLAGS[action]
        return build_range_flag_ops(*span, action, enable, rev, specs), label
    if action == "motif":
        return build_motif_scaffold_ops(board.atoms_meta, range_indices(*span), rev)
    if action == "delete":
        return build_delete_segment_ops(block), "已删除片段"
    if action == "toggle":
        if block.realized_length:
            return [("segments/collapse", {})], "已折叠片段"
        return [("segments/realize", {"seed": None})], "已展开片段"
    if action in ("fix_pose", "free_pose"):
        payload = dict(condition="coordinate", enabled=action == "fix_pose", value=None,
                       scope="atom", atom_indices=list(block.atom_indices), expected_revision=rev)
        return [("conditions", payload)], "已更新配体姿态"
    editor = board.inspector if board.mode != "polymer" else board.polymer
    lo, hi = editor.length.slider.values()
    chain_type = editor.chain_type.currentData()
    if action == "resize":
        ops = build_resize_segment_ops(board.atoms_meta, block, lo, hi, chain_type)
        return ops, f"已更新片段长度 {lo}–{hi}"
    if action == "ligand":
        ligand = [board.atoms_meta[i] for i in block.atom_indices]
        return build_ligand_binder_ops(ligand, rev, remove_protein=False, pose_fixed=block.pose_fixed,
                                       minimum=lo, maximum=hi, chain_type=chain_type)
    if action == "replace":
        return build_replace_with_segment_ops(board.atoms_meta, range_indices(*span), lo, hi,
                                              chain_type=chain_type)
    return build_insert_segment_for_range_ops(*span, action, lo, hi, chain_type), "已插入可变片段"


def _block_key(block):
    if block is None:
        return None
    return block.kind, block.chain_id, block.segment_index, block.res_id, block.res_name


class ChainSegmentBoard(QtWidgets.QWidget):
    """Board state is per session. Only direct user gestures emit selection changes."""

    rangeChanged = Signal(object, int, int)
    rangeCommitted = Signal(object, int, int)
    blockSelected = Signal(object)
    editRequested = Signal(object, str)
    errorOccurred = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("contigBoard")
        self.setAttribute(QtCore.Qt.WA_StyledBackground)
        self._contexts = {}
        self.session_id = None
        self.active_track = self.active_block = self._last_range = None
        self.start_pos = self.end_pos = 0
        self.tracks = []
        self.mode = "empty"
        body = _column(self)
        self.empty = QtWidgets.QLabel("打开输入结构后，在链上点击或拖动选择残基。")
        self.empty.setProperty("role", "muted")
        body.addWidget(self.empty)
        self.header = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(self.header)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(_Legend(), 1)
        self.add_chain = _action("+ 新设计链", self._new_chain, "compactSegment")
        row.addWidget(self.add_chain)
        body.addWidget(self.header)
        self.track_list = _TrackList()
        body.addWidget(self.track_list)
        self.pages = QtWidgets.QStackedWidget()
        self.polymer = _RangeInspector()
        self.inspector = _BlockInspector()
        self.notice = QtWidgets.QLabel()
        self.notice.setAlignment(QtCore.Qt.AlignCenter)
        self.notice.setProperty("role", "muted")
        for page in (self.polymer, self.inspector, self.notice):
            self.pages.addWidget(page)
        body.addWidget(self.pages)
        self.polymer.selectAll.connect(self._select_all)
        self.inspector.returnRequested.connect(self._return)
        self.polymer.actionRequested.connect(self._apply)
        self.inspector.actionRequested.connect(self._apply)
        self.polymer.inputs.slider.rangeChanged.connect(lambda a, b: self._range(a, b, False))
        self.polymer.inputs.slider.rangeCommitted.connect(lambda a, b: self._range(a, b, True))
        install_wheel_guard(self)
        self.set_view({}, ())

    def _apply(self, action):
        try:
            ops, message = _operations(self, action)
            self.editRequested.emit(ops, message)
        except (IndexError, KeyError, ValueError) as error:
            self.errorOccurred.emit(error)

    def set_view(self, view, atoms_meta, specs=None, *, layers=None):
        """Refresh tracks and rebind selection to new objects in the active session."""
        sid = view.get("session_id", "")
        if self.session_id is not None and self.active_track:
            self._contexts[self.session_id] = self._last_range, _block_key(self.active_block)
        self.session_id = sid
        self.specs, self.atoms_meta = specs, atoms_meta
        self.revision = int(view.get("revision") or 0)
        self.tracks = build_chain_tracks(view, atoms_meta, specs, layers=layers)
        self.track_list.populate(self.tracks, self._choose_range, self._choose_block)
        self.empty.setVisible(not self.tracks)
        for widget in (self.header, self.track_list, self.pages):
            widget.setVisible(bool(self.tracks))
        self.mode = "empty"
        self.active_track = self.active_block = None
        if not self.tracks:
            self._contexts.clear()
            self._last_range = None
            return
        self._last_range, key = self._contexts.get(sid, (None, None))
        if self.polymer.position:
            self.polymer.open_insert(None)
        if key:
            for track in self.tracks:
                for block in track.blocks:
                    if _block_key(block) == key:
                        self._show_block(track, block)
                        return
        self._restore_range()

    def _restore_range(self):
        chain, start, end, first_id, last_id = self._last_range or (None, 0, 0, "", "")
        for track in self.tracks:
            if track.residues and track.chain_id == chain:
                last = track.total_residues - 1
                by_label = {r.display_label: r.pos for r in track.residues}
                if len(by_label) == track.total_residues:
                    start = by_label.get(first_id, start)
                    end = by_label.get(last_id, end)
                self._show_range(track, *sorted((min(start, last), min(end, last))))
                return
        for track in self.tracks:
            if track.residues:
                self._show_range(track, 0, track.total_residues - 1)
                return
        self._show_block(self.tracks[0], self.tracks[0].blocks[0])

    def _range(self, low, high, commit):
        self._choose_range(self.active_track, low - 1, high - 1, commit)

    def _select_all(self):
        self._choose_range(self.active_track, 0, self.active_track.total_residues - 1, True)

    def _choose_range(self, track, start, end, commit):
        self._show_range(track, start, end)
        signal = self.rangeCommitted if commit else self.rangeChanged
        signal.emit(track, start, end)

    def _show_range(self, track, start, end):
        if track is not self.active_track and self.polymer.position:
            self.polymer.open_insert(None)
        self.mode = "polymer"
        self.active_track, self.active_block = track, None
        self.start_pos, self.end_pos = start, end
        self._last_range = (track.chain_id, start, end, track.residues[start].display_label,
                            track.residues[end].display_label)
        self.track_list.select(track, start, end, None)
        self.polymer.display(track, start, end, self.specs)
        self.pages.setCurrentWidget(self.polymer)

    def _choose_block(self, track, block):
        self._show_block(track, block)
        self.blockSelected.emit(block)

    def _show_block(self, track, block):
        self.mode = block.kind
        self.active_track, self.active_block = track, block
        self.track_list.select(track, 0, 0, block)
        self.inspector.display(block, any(t.residues for t in self.tracks), self.specs)
        self.pages.setCurrentWidget(self.inspector)

    def _return(self):
        self._restore_range()
        if self.mode == "polymer":
            self.rangeCommitted.emit(self.active_track, self.start_pos, self.end_pos)

    def _new_chain(self):
        if self.mode == "polymer":
            self.polymer.open_insert("new_chain")
        else:
            self.mode = "new_chain"
            self.inspector.display(None, True, self.specs)
            self.pages.setCurrentWidget(self.inspector)

    def sync_selection(self, indices):
        """Show exact selected spans without feeding a selection back into PyMOL."""
        selected = set(indices)
        matches = []
        for row in self.track_list.rows:
            track = row.track
            positions = [r.pos for r in track.residues if not selected.isdisjoint(r.atom_indices)]
            spans = []
            for _, group in groupby(enumerate(positions), lambda pair: pair[1] - pair[0]):
                run = list(group)
                spans.append((run[0][1], run[-1][1]))
            blocks = [b for b in track.blocks if b.kind != "polymer" and not selected.isdisjoint(b.atom_indices)]
            row.highlight(spans, blocks[0] if blocks else None)
            matches.extend((track, span, None) for span in spans)
            matches.extend((track, None, block) for block in blocks)
        if len(matches) == 1:
            track, span, block = matches[0]
            if block:
                self._show_block(track, block)
            else:
                self._show_range(track, *span)
        elif self.tracks:
            self.mode = "multiple" if matches else "clear"
            self.active_track = self.active_block = None
            self.notice.setText("多段选区 · 点击轨道可编辑单个范围" if matches else "点击色块或拖动选择残基")
            self.pages.setCurrentWidget(self.notice)
