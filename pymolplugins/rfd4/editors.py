"""Native Qt request editors with toggleable functional sections and inline drawers.

``action()`` returns a session-relative POST route and its JSON body. Selection
indices are server indices supplied by the caller, never PyMOL atom IDs. The
caller owns selection expansion for unscoped structure operations, batch guided
workflows, and all 409 confirmation handling; these widgets never authorize
target loss.
"""

from __future__ import annotations

import math
import sys

from pymol import cmd
from pymol.Qt import QtCore, QtWidgets

from pymolplugins.ui.interactions import install_wheel_guard
from pymolplugins.ui.tokens import SPACING
from pymolplugins.ui.ux_widgets import ActiveModeChipBar
from .centroid_marker import CentroidMarker
from .ui import (
    ActionChipButton,
    CompactLabel,
    ScopePill,
    SegmentedControl,
    ToggleSection,
    collapsible,
)
from .recipes import CATH_QUICK_PRESETS, ROLE_RECIPES

Signal = getattr(QtCore, "Signal", None) or QtCore.pyqtSignal


_LABELS = {
    "sequence": "序列约束", "coordinate": "坐标约束", "index": "取消索引约束",
    "hotspot": "热点", "index_group": "索引分组", "coordinate_group": "坐标分组",
    "chain_centroid": "链质心", "centroid": "链质心", "cath": "CATH 折叠类别",
    "rasa": "相对溶剂可及面积", "salt_bridge": "盐桥", "metal_coordination": "金属配位",
    "secondary_structure": "二级结构", "nucleic_acid_secondary_structure": "核酸二级结构",
    "internal_coordinate": "内部坐标", "Sequence probability": "序列概率",
    "hbond": "氢键", "pistack": "π–π 堆积", "pication": "阳离子–π",
    "saltbridge": "盐桥", "hydrophobic": "疏水作用", "metal_coord": "金属配位",
    "na_ss_state": "核酸二级结构", "cath_label": "CATH 折叠类别", "cath_fold": "CATH 折叠类别",
}
_CONDITION_CATEGORIES = (
    ("常用", ("sequence", "coordinate", "index", "hotspot")),
    ("相互作用", ("rasa", "hbond", "pistack", "pication", "saltbridge", "hydrophobic", "metal_coord",
                   "salt_bridge", "metal_coordination")),
    ("二级结构与折叠", ("secondary_structure", "na_ss_state", "cath_label",
                       "nucleic_acid_secondary_structure", "cath", "cath_fold")),
    ("分组与空间", ("index_group", "coordinate_group", "chain_centroid", "centroid")),
)
# Accepted mmCIF strings in ChainTypeInfo.STRING_TO_ENUM, passed unchanged by
# StudioDocument.insert_segment() to insert_expandable_segment().
_SEGMENT_CHAIN_TYPES = (
    ("L-蛋白", "polypeptide(L)"),
    ("D-蛋白", "polypeptide(D)"),
    ("DNA", "polydeoxyribonucleotide"),
    ("RNA", "polyribonucleotide"),
)
_UNITS = {"atoms": "原子", "residues": "残基", "chains": "链", "groups": "组", "pairs": "对"}
_ENUM_LABELS = {
    "NULL": "未设置", "NONE": "无", "HELIX": "螺旋", "SHEET": "折叠片",
    "STRAND": "链状折叠", "LOOP": "环", "COIL": "无规卷曲", "UNKNOWN": "未知",
    "DONOR": "供体", "ACCEPTOR": "受体", "BOTH": "双向", "ANY": "任意",
}
_BOND_LABELS = {
    "SINGLE": "单键", "DOUBLE": "双键", "TRIPLE": "三键",
    "AROMATIC_SINGLE": "芳香单键", "AROMATIC_DOUBLE": "芳香双键",
    "AROMATIC": "芳香键", "COORDINATION": "配位键", "ANY": "任意键",
}


def _label(key, spec):
    return _LABELS.get(key, spec.get("label", key))


def _combo(items, parent=None):
    widget = QtWidgets.QComboBox(parent)
    for label, value in items:
        widget.addItem(str(label), value)
    return widget


def _segmented_or_combo(items, parent=None):
    pairs = [(str(lbl), val) for lbl, val in items]
    if 1 <= len(pairs) <= 4 and all(len(lbl) <= 8 for lbl, _ in pairs):
        return SegmentedControl(pairs, parent)
    return _combo(pairs, parent)


def _enabled_combo(parent=None):
    return SegmentedControl([("启用 / 设置", True), ("清除", False)], parent)


def _number(spec=None, integer=False, default=None):
    spec = spec or {}
    widget = QtWidgets.QSpinBox() if integer else QtWidgets.QDoubleSpinBox()
    if not integer:
        widget.setDecimals(int(spec.get("decimals", 4)))
    lower = spec.get("minimum", -2147483647 if integer else -sys.float_info.max)
    upper = spec.get("maximum", 2147483647 if integer else sys.float_info.max)
    widget.setRange(int(lower) if integer else float(lower), int(upper) if integer else float(upper))
    widget.setSingleStep(int(spec.get("step", 1)) if integer else float(spec.get("step", 0.1)))
    value = spec.get("default") if default is None else default
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        widget.setValue(int(value) if integer else float(value))
    else:
        widget.setValue(max(lower, min(0, upper)))
    widget.setKeyboardTracking(False)
    return widget


def _numeric_value(widget, label):
    if not widget.hasAcceptableInput():
        raise ValueError("{}请输入范围内的有效数字。".format(label))
    value = widget.value()
    if not math.isfinite(value):
        raise ValueError("{}必须是有限数字。".format(label))
    return value


def _indices(values, required=True, exact=None):
    if values is None:
        values = []
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in values):
        raise ValueError("当前选择已失效，请重新同步结构并选择原子。")
    result = list(dict.fromkeys(values))
    if exact is not None and len(result) != exact:
        raise ValueError("此操作需要恰好选择 {} 个不同原子。".format(exact))
    if required and not result:
        raise ValueError("请先选择需要编辑的原子。")
    return result


def _revision(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("结构版本无效，请重新同步结构。")
    return value


def _scoped(values, scope, revision, required=True):
    if scope not in ("atom", "residue", "chain"):
        raise ValueError("选择范围必须是原子、残基或链。")
    return {"atom_indices": _indices(values, required), "scope": scope,
            "expected_revision": _revision(revision)}


def _display(value):
    if isinstance(value, (list, tuple)):
        return "[{}]".format(", ".join(_display(item) for item in value))
    if isinstance(value, bool):
        return "是" if value else "否"
    if value is None:
        return "未设置"
    return str(value)


def _resolve_enum_choice(spec: dict, candidates):
    """Match candidate enum names against ``spec['values']`` case-insensitively."""
    values = spec.get("values") or {}
    if not isinstance(values, dict) or not values:
        return False, None
    upper_map = {str(name).upper(): val for name, val in values.items()}
    for candidate in candidates:
        cand_upper = str(candidate).upper()
        if cand_upper in upper_map:
            return True, upper_map[cand_upper]
    for candidate in candidates:
        cand_upper = str(candidate).upper()
        for name_upper, val in upper_map.items():
            if cand_upper in name_upper:
                return True, val
    return False, None


class _FormEditor(QtWidgets.QWidget):
    """Base form container with an optional collapsible inline advanced drawer."""

    def __init__(self, parent=None, *, use_drawer: bool = True):
        super().__init__(parent)
        self._layout = QtWidgets.QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(SPACING["sm"])
        self._fields: dict[str, object] = {}
        self._form_widget = None
        self._notes_label = None
        self._use_drawer = bool(use_drawer)
        self._drawer_frame = None
        self._drawer_title = None
        self._drawer_close = None
        self._form_host_layout = self._layout

    def _init_drawer(self, title: str = "高级参数") -> QtWidgets.QFrame:
        frame = QtWidgets.QFrame(self)
        frame.setObjectName("inlineDrawer")
        outer = QtWidgets.QVBoxLayout(frame)
        outer.setContentsMargins(SPACING["sm"], SPACING["sm"], SPACING["sm"], SPACING["sm"])
        outer.setSpacing(SPACING["sm"])

        hdr = QtWidgets.QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(SPACING["xs"])
        lbl = QtWidgets.QLabel(title, frame)
        font = lbl.font()
        font.setBold(True)
        lbl.setFont(font)
        hdr.addWidget(lbl, 1)
        close_btn = QtWidgets.QPushButton("收起", frame)
        close_btn.setAutoDefault(False)
        close_btn.setProperty("role", "chip")
        close_btn.setCursor(QtCore.Qt.PointingHandCursor)
        close_btn.clicked.connect(self._close_drawer)
        hdr.addWidget(close_btn)
        outer.addLayout(hdr)

        host = QtWidgets.QVBoxLayout()
        host.setContentsMargins(0, 0, 0, 0)
        host.setSpacing(SPACING["xs"])
        outer.addLayout(host)

        self._drawer_frame = frame
        self._drawer_title = lbl
        self._drawer_close = close_btn
        self._form_host_layout = host
        self._layout.addWidget(frame)
        return frame

    def _close_drawer(self) -> None:
        if self._drawer_frame is not None:
            self._drawer_frame.hide()

    def _new_form(self):
        if self._form_widget is not None:
            self._form_host_layout.removeWidget(self._form_widget)
            self._form_widget.hide()
            self._form_widget.deleteLater()
        self._fields = {}
        self._notes_label = None
        self._form_widget = QtWidgets.QWidget(self._drawer_frame or self)
        self._form = QtWidgets.QFormLayout(self._form_widget)
        self._form.setContentsMargins(0, 0, 0, 0)
        self._form.setHorizontalSpacing(SPACING["sm"])
        self._form.setVerticalSpacing(SPACING["xs"])
        self._form.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        self._form.setRowWrapPolicy(QtWidgets.QFormLayout.WrapLongRows)
        self._form_host_layout.addWidget(self._form_widget)

    def _finish_form(self):
        if self._form_widget is not None:
            install_wheel_guard(self._form_widget)

    def _add(self, key, label, widget):
        self._fields[key] = widget
        self._form.addRow(label, widget)
        return widget

    def _note(self, text):
        if not text:
            return None
        if self._notes_label is None:
            self._notes_label = QtWidgets.QLabel(str(text), self._form_widget)
            self._notes_label.setProperty("role", "muted")
            self._notes_label.setWordWrap(True)
            self._form.addRow(self._notes_label)
        else:
            prev = self._notes_label.text()
            self._notes_label.setText(f"{prev}\n{text}" if prev else str(text))
        return self._notes_label


# Direct 1-click chips: (chip_id, label, cond_key_candidates, enum_candidates)
_CORE_DIRECT_CHIPS = (
    ("sequence", "序列固定", ("sequence",), None),
    ("coordinate", "坐标固定", ("coordinate",), None),
    ("index", "取消索引", ("index",), None),
    ("hotspot", "热点", ("hotspot",), None),
)
_FOLD_DIRECT_CHIPS = (
    ("ss_helix", "螺旋 H", ("secondary_structure",), ("HELIX",)),
    ("ss_sheet", "折叠 E", ("secondary_structure",), ("SHEET", "STRAND")),
    ("ss_loop", "环 L", ("secondary_structure",), ("LOOP", "COIL")),
)
_FOLD_DRAWER_CHIPS = (
    ("cath_drawer", "CATH 折叠…", ("cath_label", "cath", "cath_fold")),
    ("na_ss_drawer", "核酸二级…", ("na_ss_state", "nucleic_acid_secondary_structure")),
    ("ss_drawer", "二级结构…", ("secondary_structure",)),
)
_INTERACTION_DIRECT_CHIPS = (
    ("hbond", "氢键", ("hbond",), None),
    ("hydrophobic", "疏水", ("hydrophobic",), None),
    ("saltbridge", "盐桥", ("saltbridge", "salt_bridge"), None),
    ("pistack", "π–π 堆积", ("pistack",), None),
    ("pication", "阳离子–π", ("pication",), None),
    ("metal_coord", "金属配位", ("metal_coord", "metal_coordination"), None),
)
_INTERACTION_DRAWER_CHIPS = (
    ("rasa_drawer", "溶剂可及…", ("rasa",)),
    ("hbond_drawer", "氢键细调…", ("hbond",)),
)
_ADVANCED_KNOWN_KEYS = (
    "index_group",
    "coordinate_group",
    "chain_centroid",
    "centroid",
)


class ConditionEditor(_FormEditor):
    """Toggleable functional sections for 1-click design conditions + inline advanced drawer.

    ``configure`` accepts the server's ``schema['conditions']`` mapping.
    ``set_structure`` accepts ``StudioDocument.summary()`` unchanged.
    """

    quickApplyRequested = Signal(str, dict)
    quickRecipeRequested = Signal(str)
    removeConditionRequested = Signal(str, object)
    activeFormChanged = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent, use_drawer=True)
        self._conditions: dict[str, dict] = {}
        self._summary: dict = {}
        self._categories: dict = {}
        self._seq_prob_keys: list[str] = []
        self._active_drawer_key: str = ""
        self._drawer_open: bool = False
        self._active_selection_keys: set[str] = set()

        self._centroid_marker = CentroidMarker(self)
        self._centroid_marker.position_changed.connect(self._show_centroid_position)
        self._centroid_marker.finished.connect(self._centroid_placement_finished)
        self._centroid_has_position = False

        # Hidden backward-compatible selectors (synced for automation/tests)
        self.category_combo = QtWidgets.QComboBox(self)
        self.option_combo = QtWidgets.QComboBox(self)
        self._option_label = QtWidgets.QLabel("当前条件", self)
        self.category_combo.hide()
        self.option_combo.hide()
        self._option_label.hide()

        self.quick_chips: dict[str, ActionChipButton] = {}
        self._direct_chip_specs: dict[str, tuple[tuple[str, ...], object]] = {}
        self._drawer_chips: dict[str, tuple[ActionChipButton, tuple[str, ...]]] = {}
        self._dynamic_drawer_chips: dict[str, ActionChipButton] = {}

        # Active selection condition chips (removable)
        self.selection_chip_bar = ActiveModeChipBar(self)
        self._layout.addWidget(self.selection_chip_bar)

        # Section 1: Role recipes + core masks (expanded)
        self.sec_core = ToggleSection("快捷方案与核心约束", self, expanded=True, columns=4)
        for recipe_id, spec in ROLE_RECIPES.items():
            tone = "accent" if recipe_id == "hold_fixed" else ""
            btn = ActionChipButton(spec["label"], self.sec_core.body, tone=tone)
            btn.setToolTip(spec["tooltip"])
            btn.clicked.connect(lambda _c=False, rid=recipe_id: self.quickRecipeRequested.emit(rid))
            self.sec_core.add_chip(btn)
            self.quick_chips[recipe_id] = btn
        for chip_id, label, key_cands, enum_cands in _CORE_DIRECT_CHIPS:
            self._register_direct_chip(self.sec_core, chip_id, label, key_cands, enum_cands)
        self._layout.addWidget(self.sec_core)

        # Section 2: Secondary structure & fold (expanded)
        self.sec_fold = ToggleSection("二级结构与折叠", self, expanded=True, columns=3)
        for chip_id, label, key_cands, enum_cands in _FOLD_DIRECT_CHIPS:
            self._register_direct_chip(self.sec_fold, chip_id, label, key_cands, enum_cands)
        for chip_id, label, key_cands in _FOLD_DRAWER_CHIPS:
            self._register_drawer_chip(self.sec_fold, chip_id, label, key_cands)
        self._layout.addWidget(self.sec_fold)

        # Section 3: Molecular interactions (expanded)
        self.sec_inter = ToggleSection("分子相互作用", self, expanded=True, columns=4)
        for chip_id, label, key_cands, enum_cands in _INTERACTION_DIRECT_CHIPS:
            self._register_direct_chip(self.sec_inter, chip_id, label, key_cands, enum_cands)
        for chip_id, label, key_cands in _INTERACTION_DRAWER_CHIPS:
            self._register_drawer_chip(self.sec_inter, chip_id, label, key_cands)
        self._layout.addWidget(self.sec_inter)

        # Section 4: Groups, spatial & advanced schema conditions (collapsed by default)
        self.sec_advanced = ToggleSection("分组、空间与高级条件", self, expanded=False, columns=3)
        self._layout.addWidget(self.sec_advanced)

        # Inline advanced drawer (opens on demand when a `…` chip is clicked or focus_condition is called)
        self._init_drawer("高级条件参数")
        self._drawer_frame.hide()

        self.category_combo.currentIndexChanged.connect(self._category_changed)
        self.option_combo.currentIndexChanged.connect(self._render)
        self._refresh_all_chips()
        self._render()

    def _register_direct_chip(self, section: ToggleSection, chip_id: str, label: str, key_cands, enum_cands):
        btn = ActionChipButton(label, section.body)
        btn.setEnabled(False)
        btn.clicked.connect(lambda _c=False, cid=chip_id: self._on_quick_chip_clicked(cid))
        btn.rightClicked.connect(lambda cid=chip_id: self._on_quick_chip_clear(cid))
        section.add_chip(btn)
        self.quick_chips[chip_id] = btn
        self._direct_chip_specs[chip_id] = (tuple(key_cands), enum_cands)

    def _register_drawer_chip(self, section: ToggleSection, chip_id: str, label: str, key_cands):
        btn = ActionChipButton(label, section.body, checkable=True)
        btn.setEnabled(False)
        btn.clicked.connect(lambda _c=False, cid=chip_id: self._on_drawer_chip_clicked(cid))
        section.add_chip(btn)
        self._drawer_chips[chip_id] = (btn, tuple(key_cands))

    def _resolve_key(self, key_candidates) -> str:
        for key in key_candidates:
            spec = self._conditions.get(key)
            if spec and spec.get("visible") is not False:
                return key
        return ""

    def _resolve_quick_chip_value(self, cond_key: str, enum_candidates):
        spec = self._conditions.get(cond_key)
        if not spec or spec.get("visible") is False:
            return False, None
        kind = spec.get("kind")
        if enum_candidates:
            return _resolve_enum_choice(spec, enum_candidates)
        if kind == "enum":
            values = spec.get("values") or {}
            if not values:
                return False, None
            default_val = spec.get("default")
            for preferred in ("ANY", "BOTH", "DONOR", "ACCEPTOR"):
                found, val = _resolve_enum_choice(spec, (preferred,))
                if found and val != default_val:
                    return True, val
            for name, val in values.items():
                if str(name).upper() not in ("NULL", "NONE") and val != default_val:
                    return True, val
            return True, next(iter(values.values()))
        return True, None

    def _rebuild_advanced_section(self):
        self.sec_advanced.clear_chips()
        self._dynamic_drawer_chips.clear()

        handled_keys = set()
        for _, (key_cands, _) in self._direct_chip_specs.items():
            handled_keys.update(key_cands)
        for _, (_, key_cands) in self._drawer_chips.items():
            handled_keys.update(key_cands)

        entries: list[tuple[str, str]] = []
        for key in _ADVANCED_KNOWN_KEYS:
            spec = self._conditions.get(key)
            if spec and spec.get("visible") is not False:
                entries.append((key, _label(key, spec) + "…"))
                handled_keys.add(key)

        if self._seq_prob_keys:
            entries.append(("__seq_prob__", "序列概率…"))
            handled_keys.update(self._seq_prob_keys)

        for key, spec in self._conditions.items():
            if spec.get("visible") is False or key in handled_keys:
                continue
            entries.append((key, _label(key, spec) + "…"))

        for token_key, label in entries:
            btn = ActionChipButton(label, self.sec_advanced.body, checkable=True)
            btn.setToolTip(f"展开「{label.rstrip('…')}」高级参数面板")
            btn.clicked.connect(lambda _c=False, tk=token_key: self._toggle_drawer_for_key(tk))
            self.sec_advanced.add_chip(btn)
            self._dynamic_drawer_chips[token_key] = btn

        self.sec_advanced.setVisible(bool(entries))

    def _refresh_all_chips(self):
        has_core = any(self._resolve_key((k,)) for k in ("sequence", "coordinate"))
        for recipe_id in ROLE_RECIPES:
            btn = self.quick_chips.get(recipe_id)
            if btn is not None:
                btn.setEnabled(has_core)

        for chip_id, (key_cands, enum_cands) in self._direct_chip_specs.items():
            btn = self.quick_chips[chip_id]
            cond_key = self._resolve_key(key_cands)
            available, _ = self._resolve_quick_chip_value(cond_key, enum_cands) if cond_key else (False, None)
            btn.setEnabled(available)
            cond_label = _label(cond_key or key_cands[0], self._conditions.get(cond_key, {}))
            if available:
                btn.setToolTip(
                    f"左键点击：一键应用「{btn.text()}」（{cond_label}）\n"
                    f"右键或 Shift+点击：一键清除「{cond_label}」"
                )
            else:
                btn.setToolTip(f"当前服务端未启用「{cond_label}」")

        for chip_id, (btn, key_cands) in self._drawer_chips.items():
            cond_key = self._resolve_key(key_cands)
            btn.setEnabled(bool(cond_key))
            cond_label = _label(cond_key or key_cands[0], self._conditions.get(cond_key, {}))
            if cond_key:
                btn.setToolTip(f"点击展开或收起「{cond_label}」高级参数")
            else:
                btn.setToolTip(f"当前服务端未启用「{cond_label}」")

        self._sync_drawer_chip_states()
        self._update_section_badges()

    def _sync_drawer_chip_states(self):
        active_key = self._active_drawer_key if self._drawer_open else ""
        for _chip_id, (btn, key_cands) in self._drawer_chips.items():
            checked = bool(active_key and active_key in key_cands)
            with QtCore.QSignalBlocker(btn):
                btn.setChecked(checked)
        for token_key, btn in self._dynamic_drawer_chips.items():
            if token_key == "__seq_prob__":
                checked = bool(active_key and active_key in self._seq_prob_keys)
            else:
                checked = bool(active_key and active_key == token_key)
            with QtCore.QSignalBlocker(btn):
                btn.setChecked(checked)

    def _update_section_badges(self):
        counts = self._summary.get("condition_counts", {}) if isinstance(self._summary, dict) else {}

        def _count_for(keys):
            return sum(1 for k in keys if counts.get(k, 0) > 0)

        core_n = _count_for(("sequence", "coordinate", "index", "hotspot"))
        fold_n = _count_for(("secondary_structure", "na_ss_state", "nucleic_acid_secondary_structure", "cath", "cath_label", "cath_fold"))
        inter_n = _count_for(("hbond", "hydrophobic", "saltbridge", "salt_bridge", "pistack", "pication", "metal_coord", "metal_coordination", "rasa"))
        adv_keys = list(_ADVANCED_KNOWN_KEYS) + list(self._seq_prob_keys)
        adv_n = _count_for(adv_keys)

        self.sec_core.set_badge(f"{core_n} 项已设" if core_n else "")
        self.sec_fold.set_badge(f"{fold_n} 项已设" if fold_n else "")
        self.sec_inter.set_badge(f"{inter_n} 项已设" if inter_n else "")
        self.sec_advanced.set_badge(f"{adv_n} 项已设" if adv_n else f"{len(self._dynamic_drawer_chips)} 项")

    def _emit_quick_apply(self, cond_key: str, *, enabled: bool, value):
        payload = {
            "condition": cond_key,
            "enabled": bool(enabled),
            "value": value if enabled else None,
            "toggle_if_active": bool(enabled),
        }
        self.quickApplyRequested.emit(cond_key, payload)

    def _on_quick_chip_clicked(self, chip_id: str):
        key_cands, enum_cands = self._direct_chip_specs[chip_id]
        cond_key = self._resolve_key(key_cands)
        if not cond_key:
            return
        modifiers = QtWidgets.QApplication.keyboardModifiers()
        if modifiers & QtCore.Qt.ShiftModifier:
            self._emit_quick_apply(cond_key, enabled=False, value=None)
            return
        available, value = self._resolve_quick_chip_value(cond_key, enum_cands)
        if not available:
            return
        self._emit_quick_apply(cond_key, enabled=True, value=value)

    def _on_quick_chip_clear(self, chip_id: str):
        key_cands, _ = self._direct_chip_specs[chip_id]
        cond_key = self._resolve_key(key_cands)
        if cond_key:
            self._emit_quick_apply(cond_key, enabled=False, value=None)

    def _on_drawer_chip_clicked(self, chip_id: str):
        _btn, key_cands = self._drawer_chips[chip_id]
        cond_key = self._resolve_key(key_cands)
        if not cond_key:
            return
        self._toggle_drawer_for_key(cond_key)

    def _toggle_drawer_for_key(self, token_key: str):
        if token_key == "__seq_prob__":
            if not self._seq_prob_keys:
                return
            if self._drawer_open and self._active_drawer_key in self._seq_prob_keys:
                self._close_drawer()
                return
            target_key = self._seq_prob_keys[0]
        else:
            if self._drawer_open and self._active_drawer_key == token_key:
                self._close_drawer()
                return
            target_key = token_key

        if target_key not in self._conditions:
            return
        self._open_drawer_for_key(target_key)

    def _open_drawer_for_key(self, key: str):
        self._active_drawer_key = key
        self._drawer_open = True
        self._select_hidden_combos(key)
        self._render()
        if self._drawer_frame is not None:
            self._drawer_frame.show()
        self._sync_drawer_chip_states()
        label = _label(key, self._conditions.get(key, {}))
        self.activeFormChanged.emit(key, f"应用「{label}」")

    def _close_drawer(self):
        self._drawer_open = False
        super()._close_drawer()
        self._sync_drawer_chip_states()
        self.activeFormChanged.emit("", "应用当前条件")

    def _select_hidden_combos(self, key: str) -> bool:
        target_cat_idx = -1
        for idx in range(self.category_combo.count()):
            category = self.category_combo.itemData(idx)
            if key in self._categories.get(category, ()):
                target_cat_idx = idx
                break
        if target_cat_idx < 0:
            return False
        with QtCore.QSignalBlocker(self.category_combo):
            self.category_combo.setCurrentIndex(target_cat_idx)
        category = self.category_combo.itemData(target_cat_idx)
        members = self._categories.get(category, [])
        with QtCore.QSignalBlocker(self.option_combo):
            self.option_combo.clear()
            for member in members:
                spec = self._conditions[member]
                self.option_combo.addItem(str(spec.get("option_label") or _label(member, spec)), member)
            opt_idx = self.option_combo.findData(key)
            if opt_idx >= 0:
                self.option_combo.setCurrentIndex(opt_idx)
        return True

    def _format_selection_chip(self, entry) -> tuple[str, str, str, object]:
        overlap_count = None
        layer = entry
        if isinstance(entry, tuple) and len(entry) == 2:
            layer, overlap_count = entry
        if isinstance(layer, dict):
            key = str(layer.get("key") or layer.get("name") or "")
            raw_label = str(layer.get("label") or _label(key, self._conditions.get(key, {})))
            val_text = str(layer.get("value") or "")
            indices = layer.get("indices") or ()
            count = overlap_count if overlap_count is not None else layer.get("count", len(indices))
        else:
            key = str(getattr(layer, "key", "") or "")
            raw_label = str(getattr(layer, "label", "") or _label(key, self._conditions.get(key, {})))
            val_text = str(getattr(layer, "value", "") or "")
            indices = getattr(layer, "indices", ()) or ()
            count = overlap_count if overlap_count is not None else len(indices)

        spec = self._conditions.get(key, {})
        short_name = _label(key, spec) if key in self._conditions else raw_label
        if key in ("secondary_structure", "na_ss_state") and val_text:
            state_part = val_text.split(" · ", 1)[0].strip()
            if state_part:
                short_name = state_part
        elif key in ("chain_centroid", "centroid") and raw_label:
            short_name = raw_label
        label_text = f"{short_name} ({count})" if count else short_name
        tone = "caution" if key in ("hotspot", "index", "restraints") else "info"
        return key, label_text, tone, layer

    def set_selection_layers(self, matching_layers: list) -> None:
        """Display active conditions on the current PyMOL selection as removable chips."""
        specs = []
        active_keys: set[str] = set()
        for idx, entry in enumerate(matching_layers or ()):
            key, label_text, tone, layer = self._format_selection_chip(entry)
            if not key or not label_text:
                continue
            active_keys.add(key)
            editable = layer.get("editable", True) if isinstance(layer, dict) else getattr(layer, "editable", True)
            if not editable or key == "segment":
                continue
            chip_key = f"{key}:{idx}"
            specs.append(
                (
                    chip_key,
                    label_text,
                    tone,
                    lambda k=key, lyr=layer: self.removeConditionRequested.emit(k, lyr),
                )
            )
        self._active_selection_keys = active_keys
        self.selection_chip_bar.set_chips(specs)
        for chip_id, (key_cands, enum_cands) in self._direct_chip_specs.items():
            btn = self.quick_chips[chip_id]
            if enum_cands is None:
                btn.set_active(any(k in active_keys for k in key_cands))
            else:
                btn.set_active(False)

    def configure(self, conditions: dict):
        previous = self._key()
        self._conditions = dict(conditions or {})
        self._categories = {}
        self._seq_prob_keys = []
        category_for_key = {key: ("category", label)
                            for label, keys in _CONDITION_CATEGORIES for key in keys}
        keys = [key for _, members in _CONDITION_CATEGORIES for key in members if key in self._conditions]
        keys += [key for key in self._conditions if key not in keys]
        for key in keys:
            spec = self._conditions[key]
            if spec.get("visible") is False:
                continue
            group = spec.get("editor_group")
            if group == "Sequence probability":
                self._seq_prob_keys.append(key)
            category = ("group", group) if group else category_for_key.get(key, ("category", "其他条件"))
            self._categories.setdefault(category, []).append(key)
        order = [("category", label) for label, _ in _CONDITION_CATEGORIES]
        order.append(("group", "Sequence probability"))
        order += [category for category in self._categories if category not in order and category != ("category", "其他条件")]
        order.append(("category", "其他条件"))
        self._categories = {category: self._categories[category] for category in order if category in self._categories}
        self.category_combo.blockSignals(True)
        self.category_combo.clear()
        selected = 0
        for category, members in self._categories.items():
            label = _LABELS.get(category[1], category[1])
            self.category_combo.addItem(label, category)
            if previous in members:
                selected = self.category_combo.count() - 1
        self.category_combo.setCurrentIndex(selected)
        self.category_combo.blockSignals(False)

        self._rebuild_advanced_section()
        self._refresh_all_chips()
        self._category_changed()
        index = self.option_combo.findData(previous)
        if index >= 0:
            self.option_combo.setCurrentIndex(index)

    def _capture_form_state(self) -> dict:
        key = self._key()
        if not key or not self._fields:
            return {}
        state = {"key": key}
        if "group_action" in self._fields:
            state["group_action"] = self._fields["group_action"].currentData()
        if "group_id" in self._fields:
            state["group_id"] = self._fields["group_id"].currentData()
        if "enabled" in self._fields:
            state["enabled"] = self._fields["enabled"].currentData()
        if "value" in self._fields:
            widget = self._fields["value"]
            if isinstance(widget, (QtWidgets.QComboBox, SegmentedControl)):
                state["value_kind"] = "combo"
                state["value"] = widget.currentData()
            elif isinstance(widget, (QtWidgets.QSpinBox, QtWidgets.QDoubleSpinBox)):
                state["value_kind"] = "number"
                state["value"] = widget.value()
            elif isinstance(widget, QtWidgets.QLineEdit):
                state["value_kind"] = "text"
                state["value"] = widget.text()
        if "chain" in self._fields:
            chain = self._fields["chain"].currentData()
            state["chain"] = chain
            entry = next((row for row in self._state("centroids", key) if row["chain"] == chain), {})
            state["chain_server_pos"] = entry.get("target") or entry.get("current")
        if "vector" in self._fields:
            state["vector"] = [spin.value() for spin in self._fields["vector"]]
            state["centroid_has_position"] = self._centroid_has_position
        toggle = getattr(self, "overview_toggle", None)
        if toggle is not None:
            state["overview_expanded"] = toggle.isChecked()
        return state

    def _restore_form_state(self, state: dict) -> None:
        if not state or state.get("key") != self._key():
            return
        for field_name in ("group_action", "group_id", "enabled"):
            if field_name in state and field_name in self._fields:
                widget = self._fields[field_name]
                idx = widget.findData(state[field_name])
                if idx >= 0:
                    with QtCore.QSignalBlocker(widget):
                        widget.setCurrentIndex(idx)
        if "value" in state and "value" in self._fields:
            widget = self._fields["value"]
            vkind = state.get("value_kind")
            if vkind == "combo" and isinstance(widget, (QtWidgets.QComboBox, SegmentedControl)):
                idx = widget.findData(state["value"])
                if idx >= 0:
                    with QtCore.QSignalBlocker(widget):
                        widget.setCurrentIndex(idx)
            elif vkind == "number" and isinstance(widget, (QtWidgets.QSpinBox, QtWidgets.QDoubleSpinBox)):
                with QtCore.QSignalBlocker(widget):
                    widget.setValue(state["value"])
            elif vkind == "text" and isinstance(widget, QtWidgets.QLineEdit):
                with QtCore.QSignalBlocker(widget):
                    widget.setText(state["value"])
        if "chain" in state and "chain" in self._fields:
            combo = self._fields["chain"]
            idx = combo.findData(state["chain"])
            if idx >= 0:
                with QtCore.QSignalBlocker(combo):
                    combo.setCurrentIndex(idx)
                self._load_centroid()
                entry = next(
                    (row for row in self._state("centroids", self._key()) if row["chain"] == state["chain"]),
                    {},
                )
                new_server_pos = entry.get("target") or entry.get("current")
                if "vector" in state and new_server_pos == state.get("chain_server_pos"):
                    self._centroid_has_position = bool(state.get("centroid_has_position", False))
                    self._show_centroid_position(state["vector"])
        elif "vector" in state and "vector" in self._fields:
            self._show_centroid_position(state["vector"])
        if state.get("overview_expanded") and getattr(self, "overview_toggle", None) is not None:
            self.overview_toggle.setChecked(True)
        self._update_fields()

    def set_structure(self, summary: dict):
        captured = self._capture_form_state()
        self._summary = dict(summary or {})
        self._update_section_badges()
        self._render()
        self._restore_form_state(captured)

    def focus_condition(self, key: str, raw_value=None, chain: str = "") -> bool:
        """Jump to condition ``key``, open the inline drawer, and optionally pre-fill value or chain."""
        if key not in self._conditions:
            return False
        if not self._select_hidden_combos(key):
            return False
        self._active_drawer_key = key
        self._drawer_open = True
        self._render()
        if self._drawer_frame is not None:
            self._drawer_frame.show()
        self._sync_drawer_chip_states()

        spec = self._conditions[key]
        kind = spec.get("kind")

        if chain and "chain" in self._fields:
            chain_combo = self._fields["chain"]
            c_idx = chain_combo.findData(chain)
            if c_idx < 0:
                c_idx = chain_combo.findText(str(chain))
            if c_idx >= 0:
                with QtCore.QSignalBlocker(chain_combo):
                    chain_combo.setCurrentIndex(c_idx)
                self._load_centroid()

        if raw_value is not None:
            if "enabled" in self._fields:
                en_ctrl = self._fields["enabled"]
                en_idx = en_ctrl.findData(True)
                if en_idx >= 0:
                    with QtCore.QSignalBlocker(en_ctrl):
                        en_ctrl.setCurrentIndex(en_idx)
            if kind == "enum" and "value" in self._fields:
                ctrl = self._fields["value"]
                v_idx = ctrl.findData(raw_value)
                if v_idx < 0:
                    found, resolved = _resolve_enum_choice(spec, (str(raw_value),))
                    if found:
                        v_idx = ctrl.findData(resolved)
                if v_idx < 0:
                    raw_str = str(raw_value).strip()
                    for enum_name, enum_val in (spec.get("values") or {}).items():
                        if _ENUM_LABELS.get(enum_name) == raw_str:
                            v_idx = ctrl.findData(enum_val)
                            break
                if v_idx < 0:
                    v_idx = ctrl.findText(str(raw_value))
                if v_idx >= 0:
                    with QtCore.QSignalBlocker(ctrl):
                        ctrl.setCurrentIndex(v_idx)
            elif kind in ("scalar", "integer", "pair") and "value" in self._fields:
                widget = self._fields["value"]
                try:
                    num = int(raw_value) if kind == "integer" else float(raw_value)
                    if math.isfinite(num):
                        with QtCore.QSignalBlocker(widget):
                            widget.setValue(num)
                except (TypeError, ValueError):
                    pass
            elif kind == "text" and "value" in self._fields:
                with QtCore.QSignalBlocker(self._fields["value"]):
                    self._fields["value"].setText(str(raw_value))
            elif kind == "vector3" and "vector" in self._fields:
                if isinstance(raw_value, (list, tuple)) and len(raw_value) == 3:
                    try:
                        coords = [float(v) for v in raw_value]
                        if all(math.isfinite(v) for v in coords):
                            self._centroid_has_position = True
                            self._show_centroid_position(coords)
                    except (TypeError, ValueError):
                        pass

        self._update_fields()
        self.activeFormChanged.emit(key, f"应用「{_label(key, spec)}」")
        return True

    def _resolve_restraint_pair(self, atom_indices: list[int], pair=None, restraint_id=None) -> list[int]:
        if pair is not None:
            if isinstance(pair, (list, tuple)) and len(pair) == 2 and all(
                not isinstance(v, bool) and isinstance(v, int) and v >= 0 for v in pair
            ):
                return _indices(list(pair), exact=2)
            raise ValueError("提供的距离约束原子对无效，需要 2 个不同的非负原子索引。")
        if restraint_id is not None:
            target_id = str(restraint_id)
            for row in self._summary.get("condition_editors", {}).get("restraints", ()):
                if not isinstance(row, dict):
                    continue
                if row.get("id") is not None and str(row["id"]) == target_id:
                    row_indices = row.get("atom_indices")
                    if not row_indices and row.get("atom1") is not None and row.get("atom2") is not None:
                        row_indices = [row["atom1"], row["atom2"]]
                    if row_indices:
                        return _indices(list(row_indices), exact=2)
            raise ValueError(f"未在当前结构中找到编号为「{target_id}」的距离约束。")
        return _indices(atom_indices, exact=2)

    def build_remove_action(
        self,
        key: str,
        atom_indices: list[int],
        scope: str,
        revision: int,
        chain: str = "",
        pair=None,
        restraint_id=None,
    ) -> tuple[str, dict]:
        """Construct the server edit route & payload to clear ``key`` on selection/chain."""
        if not key or not isinstance(key, str):
            raise ValueError("缺少有效的条件标识，无法删除。")
        if key == "segment":
            raise ValueError("可变片段属于结构编辑，不能通过删除条件移除；请在「结构操作」中折叠或删除原子。")

        spec = self._conditions.get(key, {})
        kind = spec.get("kind")

        if key == "restraints":
            atoms = self._resolve_restraint_pair(atom_indices, pair=pair, restraint_id=restraint_id)
            return "distance-restraints", {"atom1": atoms[0], "atom2": atoms[1], "action": "remove"}

        if spec.get("group_editor") or key in ("index_group", "coordinate_group"):
            payload = _scoped(atom_indices, scope, revision)
            payload.update(condition=key, action="remove")
            return "groups", payload

        if (kind == "vector3" and spec.get("level") == "chain") or key in ("chain_centroid", "centroid"):
            target_chain = str(chain or "").strip()
            if not target_chain:
                rows = [r for r in self._state("centroids", key) if r.get("target") is not None]
                if len(rows) == 1:
                    target_chain = str(rows[0]["chain"])
                else:
                    raise ValueError("请指定要清除质心的目标链。")
            return "centroids", {
                "condition": key,
                "chain": target_chain,
                "value": None,
                "expected_revision": _revision(revision),
            }

        if kind == "operation" or key in ("internal_coordinate", "internal_coords"):
            if key not in ("internal_coordinate", "internal_coords"):
                raise ValueError(f"条件「{_label(key, spec)}」属于专用结构操作，不能直接删除。")
            payload = _scoped(atom_indices, scope, revision)
            payload["enabled"] = False
            return "internal-coords", payload

        if key not in self._conditions:
            raise ValueError(f"不支持直接删除条件「{key}」（服务端未定义此可编辑条件）。")
        if spec.get("editable") is False:
            raise ValueError(f"条件「{_label(key, spec)}」为只读条件，不能删除。")
        if kind not in ("mask", "enum", "scalar", "integer", "text", "vector3", "pair"):
            raise ValueError(f"条件「{_label(key, spec)}」的类型（{kind}）不支持直接删除。")

        if kind == "pair":
            atoms = _indices(list(pair), exact=2) if pair is not None else _indices(atom_indices, exact=2)
            payload = _scoped(atoms, "atom", revision)
        else:
            payload = _scoped(atom_indices, scope, revision)

        payload.update(condition=key, enabled=False, value=None)
        return "conditions", payload

    def _key(self):
        return self.option_combo.currentData()

    def _category_changed(self, *_):
        category = self.category_combo.currentData()
        members = self._categories.get(category, [])
        self.option_combo.blockSignals(True)
        self.option_combo.clear()
        for key in members:
            spec = self._conditions[key]
            self.option_combo.addItem(str(spec.get("option_label") or _label(key, spec)), key)
        self.option_combo.blockSignals(False)
        self._render()

    def _state(self, field, key):
        return self._summary.get("condition_editors", {}).get(field, {}).get(key, [])

    def _switch_seq_prob_token(self, index: int):
        combo = self._fields.get("seq_prob_token")
        if combo is None or index < 0:
            return
        new_key = combo.itemData(index)
        if new_key and new_key != self._key():
            self._open_drawer_for_key(new_key)

    def _render(self, *_):
        self._centroid_marker.stop()
        self._new_form()
        key = self._key()
        if key not in self._conditions:
            if self._drawer_title is not None:
                self._drawer_title.setText("高级条件参数")
            self._note("请连接服务器以读取条件定义。")
            self._finish_form()
            return

        spec = self._conditions[key]
        kind = spec.get("kind")
        if self._drawer_title is not None:
            self._drawer_title.setText(f"高级参数 · {_label(key, spec)}")

        if key in self._seq_prob_keys and len(self._seq_prob_keys) > 1:
            token_combo = _combo([
                (str(self._conditions[k].get("option_label") or _label(k, self._conditions[k])), k)
                for k in self._seq_prob_keys
            ])
            t_idx = token_combo.findData(key)
            if t_idx >= 0:
                with QtCore.QSignalBlocker(token_combo):
                    token_combo.setCurrentIndex(t_idx)
            token_combo.currentIndexChanged.connect(self._switch_seq_prob_token)
            self._add("seq_prob_token", "氨基酸 / Token", token_combo)

        if spec.get("group_editor"):
            mode = self._add(
                "group_action",
                "分组操作",
                SegmentedControl([
                    ("新建组", "new"),
                    ("加入组", "add"),
                    ("移出", "remove"),
                    ("删整组", "delete"),
                ]),
            )
            groups = self._state("groups", key)
            self._add(
                "group_id",
                "现有组",
                _combo([
                    ("组 {} · {} 原子{}".format(
                        group["id"], group["count"],
                        "（不可删除）" if not group.get("can_delete", True) else "",
                    ), group["id"])
                    for group in groups
                ]),
            )
            mode.currentIndexChanged.connect(self._update_fields)
            self._note("删除整组无需选择原子；移出分组仅影响当前选择。")
        else:
            mode = self._add("enabled", "操作", _enabled_combo())
            if spec.get("invert_mask"):
                mode.setItemText(0, "取消索引")
                mode.setItemText(1, "恢复索引")
                self._note("启用表示取消所选位置的索引约束，不是固定索引。")
            if kind == "enum":
                choices = spec.get("values", {})
                items = [(_ENUM_LABELS.get(name, name), value) for name, value in choices.items()]
                widget = self._add("value", "取值", _segmented_or_combo(items))
                index = widget.findData(spec.get("default"))
                if index >= 0:
                    widget.setCurrentIndex(index)
            elif kind in ("scalar", "integer", "pair"):
                self._add("value", "距离（Å）" if kind == "pair" else "取值",
                          _number(spec, integer=kind == "integer"))
            elif kind == "text":
                text = QtWidgets.QLineEdit()
                if spec.get("default") is not None:
                    text.setText(str(spec["default"]))
                if key in ("cath", "cath_fold", "cath_label"):
                    text.setPlaceholderText("例如 1.10 或 2.60.40（或点击下方预设）")
                self._add("value", "文本", text)
                if key in ("cath", "cath_fold", "cath_label"):
                    preset_box = QtWidgets.QWidget(self._form_widget)
                    pgrid = QtWidgets.QGridLayout(preset_box)
                    pgrid.setContentsMargins(0, 0, 0, 0)
                    pgrid.setHorizontalSpacing(SPACING["xs"])
                    pgrid.setVerticalSpacing(SPACING["xs"])
                    for idx, (code, label) in enumerate(CATH_QUICK_PRESETS):
                        btn = ActionChipButton(label, preset_box)
                        btn.setToolTip(f"填入 CATH 折叠代码 {code}")
                        btn.clicked.connect(
                            lambda _c=False, c=code, ed=text, en=mode: self._apply_cath_preset(c, ed, en)
                        )
                        pgrid.addWidget(btn, idx // 3, idx % 3)
                    self._form.addRow("常用折叠", preset_box)
            elif kind == "vector3":
                if spec.get("level") == "chain":
                    chains = self._state("centroids", key)
                    self._add("chain", "目标链", _segmented_or_combo([(entry["chain"], entry["chain"]) for entry in chains]))
                vector_widget = QtWidgets.QWidget()
                row = QtWidgets.QHBoxLayout(vector_widget)
                row.setContentsMargins(0, 0, 0, 0)
                row.setSpacing(SPACING["xs"])
                vector = []
                default = spec.get("default")
                for axis in range(3):
                    axis_spec = dict(spec)
                    axis_spec.pop("default", None)
                    widget = _number(axis_spec, default=default[axis] if isinstance(default, (list, tuple)) else 0)
                    widget.setPrefix("XYZ"[axis] + " ")
                    row.addWidget(widget)
                    vector.append(widget)
                self._fields["vector"] = vector
                self._form.addRow("坐标（Å）", vector_widget)
                if "chain" in self._fields:
                    self._add_centroid_placement()
                    self._fields["chain"].currentIndexChanged.connect(self._load_centroid)
                    self._load_centroid()
            elif kind not in ("mask", "operation"):
                self._note("此服务器条件类型尚不可编辑：{}".format(kind))
            if kind == "operation":
                self._note("内部坐标通过专用结构操作接口应用。")
            mode.currentIndexChanged.connect(self._update_fields)

        level = {"atom": "原子", "residue": "残基", "chain": "链"}.get(spec.get("level"), spec.get("level", ""))
        self._note("层级：{} · 清除恢复默认：{}".format(level or "按选择范围", _display(spec.get("default"))))
        self._update_fields()
        self._add_overview(key, spec)
        self._finish_form()

    def _apply_cath_preset(self, code: str, text_edit: QtWidgets.QLineEdit, enabled_ctrl: SegmentedControl):
        if code == "x.x.x.x":
            idx = enabled_ctrl.findData(False)
            if idx >= 0:
                enabled_ctrl.setCurrentIndex(idx)
            text_edit.setText("")
        else:
            idx = enabled_ctrl.findData(True)
            if idx >= 0:
                enabled_ctrl.setCurrentIndex(idx)
            text_edit.setText(code)

    def _update_fields(self, *_):
        if "group_action" in self._fields:
            self._fields["group_id"].setEnabled(self._fields["group_action"].currentData() in ("add", "delete"))
        elif "enabled" in self._fields:
            enabled = bool(self._fields["enabled"].currentData())
            if "value" in self._fields:
                self._fields["value"].setEnabled(enabled)
            for widget in self._fields.get("vector", []):
                widget.setEnabled(enabled)
            placement = self._fields.get("place_centroid")
            if placement is not None:
                placement.setEnabled(enabled and self._fields["chain"].currentData() is not None)
                if not placement.isEnabled():
                    self._centroid_marker.stop()

    def _load_centroid(self, *_):
        self._centroid_marker.stop()
        chain = self._fields["chain"].currentData()
        entry = next((row for row in self._state("centroids", self._key()) if row["chain"] == chain), {})
        value = entry.get("target") or entry.get("current")
        self._centroid_has_position = value is not None
        self._show_centroid_position(value if value is not None else (0.0, 0.0, 0.0))

    def _add_centroid_placement(self):
        control = QtWidgets.QPushButton("在 3D 中定位")
        control.setCheckable(True)
        control.setAutoDefault(False)
        self._add("place_centroid", "", control)
        hint = QtWidgets.QLabel()
        hint.setProperty("role", "muted")
        hint.setWordWrap(True)
        hint.hide()
        self._add("placement_hint", "", hint)
        control.toggled.connect(self._place_centroid)
        for spin in self._fields["vector"]:
            spin.valueChanged.connect(self._centroid_value_edited)

    def _place_centroid(self, active):
        if not active:
            self._centroid_marker.stop()
            self._centroid_placement_finished()
            return
        coordinates = tuple(spin.value() for spin in self._fields["vector"])
        if not self._centroid_has_position:
            coordinates = tuple(cmd.get_position())
        try:
            self._centroid_marker.start(coordinates, self._fields["chain"].currentData())
        except Exception as error:
            self._centroid_placement_finished()
            hint = self._fields["placement_hint"]
            hint.setText(str(error))
            hint.show()
            return
        self._centroid_has_position = True
        self._show_centroid_position(coordinates)
        self._fields["place_centroid"].setText("结束定位")
        hint = self._fields["placement_hint"]
        hint.setText("Shift + 中键平移，Shift + 右键调整深度。")
        hint.show()

    def _centroid_placement_finished(self):
        control = self._fields.get("place_centroid")
        if control is not None:
            with QtCore.QSignalBlocker(control):
                control.setChecked(False)
            control.setText("在 3D 中定位")
            self._fields["placement_hint"].hide()

    def _show_centroid_position(self, coordinates):
        for spin, value in zip(self._fields.get("vector", ()), coordinates):
            with QtCore.QSignalBlocker(spin):
                spin.setValue(value)

    def _centroid_value_edited(self, *_):
        self._centroid_has_position = True
        if self._centroid_marker.name:
            self._centroid_marker.move(tuple(spin.value() for spin in self._fields["vector"]))

    def hideEvent(self, event):
        self._centroid_marker.stop()
        super().hideEvent(event)

    def _add_overview(self, key, spec):
        lines = []
        entries = [entry for entry in self._summary.get("annotations", []) if entry.get("name") == key]
        for entry in entries:
            lines.append("已设置：{} {}".format(entry.get("count", 0), _UNITS.get(entry.get("unit"), entry.get("unit", ""))))
            for item in entry.get("values", []):
                value = item.get("value", "已启用")
                if spec.get("kind") == "mask" and spec.get("invert_mask"):
                    value = "已取消索引约束"
                lines.append("{} · {} 原子".format(_display(value), item.get("count", 0)))
        if not entries:
            count = self._summary.get("condition_counts", {}).get(key, 0)
            lines.append("已设置数量：{}".format(count) if count else "当前没有非默认条件值。")
        for group in self._state("groups", key):
            lines.append("组 {}：{} 原子{}".format(group["id"], group["count"], "（不可删除）" if not group.get("can_delete", True) else ""))
        for entry in self._state("centroids", key):
            lines.append("链 {}：当前质心 {}；目标 {}".format(entry["chain"], _display(entry.get("current")), _display(entry.get("target"))))
        overview = QtWidgets.QPlainTextEdit()
        overview.setReadOnly(True)
        overview.setPlainText("\n".join(lines))
        overview.setMaximumHeight(78)
        self._fields["overview"] = overview
        details = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(details)
        layout.setContentsMargins(0, 0, 0, 0)
        summary = CompactLabel(lines[0] if entries else "已设置 %s" % self._summary.get("condition_counts", {}).get(key, 0))
        layout.addWidget(summary)
        self.overview_toggle = collapsible("当前状态详情", overview, layout)
        self._form.addRow(details)

    def action(self, atom_indices: list[int], scope: str, revision: int) -> tuple[str, dict]:
        key = self._key()
        if key not in self._conditions:
            raise ValueError("请先连接服务器并选择条件。")
        spec = self._conditions[key]
        kind = spec.get("kind")
        if spec.get("group_editor"):
            action = self._fields["group_action"].currentData()
            payload = _scoped(atom_indices, scope, revision, required=action != "delete")
            payload.update(condition=key, action=action)
            if action in ("add", "delete"):
                group_id = self._fields["group_id"].currentData()
                group = next((item for item in self._state("groups", key) if item["id"] == group_id), None)
                if group is None:
                    raise ValueError("请先选择一个现有分组。")
                if action == "delete" and not group.get("can_delete", True):
                    raise ValueError("默认未分配组不能删除。")
                payload["group_id"] = group_id
            return "groups", payload
        enabled = self._fields["enabled"].currentData()
        value = None
        if enabled:
            widget = self._fields.get("value")
            if kind == "enum":
                value = widget.currentData()
                if value is None:
                    raise ValueError("服务器未提供可用的条件取值。")
            elif kind in ("scalar", "integer", "pair"):
                value = _numeric_value(widget, "条件值")
                if kind == "pair" and value <= 0:
                    raise ValueError("距离必须大于 0。")
            elif kind == "text":
                value = widget.text()
            elif kind == "vector3":
                coordinates = self._centroid_marker.position()
                if coordinates is not None:
                    self._show_centroid_position(coordinates)
                value = [_numeric_value(widget, "XYZ"[axis] + " 坐标") for axis, widget in enumerate(self._fields["vector"])]
        if kind == "vector3" and spec.get("level") == "chain":
            chain = self._fields["chain"].currentData()
            if chain is None:
                raise ValueError("请先载入结构并选择目标链。")
            return "centroids", {"condition": key, "chain": chain, "value": value,
                                 "expected_revision": _revision(revision)}
        payload = _scoped(atom_indices, scope, revision)
        if kind == "operation":
            if key not in ("internal_coordinate", "internal_coords"):
                raise ValueError("此条件需要服务器专用操作，不能作为普通条件提交。")
            payload["enabled"] = enabled
            return "internal-coords", payload
        if kind not in ("mask", "enum", "scalar", "integer", "text", "vector3", "pair"):
            raise ValueError("此服务器条件类型尚不可编辑。")
        if kind == "pair":
            _indices(atom_indices, exact=2)
            payload["scope"] = "atom"
        payload.update(condition=key, enabled=enabled, value=value)
        return "conditions", payload


_GUIDED_WORKFLOW_MODES = frozenset({"replace_with_segment", "scaffold_motif", "design_around_ligand"})

_OP_ACTION_LABELS = {
    "segments": "插入片段",
    "replace_with_segment": "替换为片段",
    "scaffold_motif": "构建 Motif 支架",
    "design_around_ligand": "构建配体结合蛋白",
    "segments/realize": "展开片段",
    "delete": "删除选中原子",
    "chains": "应用链名",
    "combine": "合并所选会话",
    "distance-restraints": "应用距离约束",
    "bonds": "应用键编辑",
    "charges": "应用电荷修改",
    "protonate": "执行质子化",
    "internal-coords": "应用内部坐标",
    "internal-coords/clear-targets": "清除内部坐标目标",
}


class OperationEditor(_FormEditor):
    """Toggleable functional sections for structure editing & guided design workflows."""

    quickOperationRequested = Signal(str, dict)
    guidedWorkflowRequested = Signal(str, dict)
    auxActionRequested = Signal(str)
    activeFormChanged = Signal(str, str)

    _OPERATIONS = (
        ("插入可变长度片段", "segments"), ("展开片段", "segments/realize"),
        ("折叠片段", "segments/collapse"), ("删除所选原子", "delete"),
        ("重编号残基", "reset-residue-ids"), ("撤销", "undo"),
        ("重置全部条件", "conditions/reset"), ("调整电荷", "charges"),
        ("质子化", "protonate"), ("分配链", "chains"), ("编辑键", "bonds"),
        ("从 CCD 推断键", "bonds/infer-ccd"), ("距离约束", "distance-restraints"),
        ("内部坐标约束", "internal-coords"), ("清除内部坐标目标", "internal-coords/clear-targets"),
        ("合并会话结构", "combine"),
    )

    def __init__(self, parent=None):
        super().__init__(parent, use_drawer=True)
        self._capabilities: dict = {}
        self._summary: dict = {}
        self._sessions: list[tuple[str, str]] = []
        self._selection_ctx = {
            "atom_count": 0,
            "residue_count": 0,
            "chain_count": 0,
            "chains": (),
            "has_ligands": False,
        }
        self._active_mode: str = "segments"
        self._drawer_open: bool = True

        # Hidden backward-compatible combo
        self.operation_combo = _combo(self._OPERATIONS, self)
        self.operation_combo.hide()
        self.operation_combo.currentIndexChanged.connect(self._on_hidden_combo_changed)

        # Live selection eligibility pill (anti Mode Error)
        self.scope_pill = ScopePill("请选择目标或点击下方结构操作", self, tone="neutral")
        self._layout.addWidget(self.scope_pill)

        self._drawer_chips: dict[str, ActionChipButton] = {}
        self.quick_ops: dict[str, ActionChipButton] = {}

        # Section 1: Guided workflows & expandable segments (expanded)
        self.sec_guided = ToggleSection("引导式设计与片段", self, expanded=True, columns=3)
        self._add_drawer_chip(self.sec_guided, "segments", "插入片段…", "在所选残基前后或新链中插入可变长度片段（支持 L/D 蛋白、DNA、RNA）")
        self._add_drawer_chip(self.sec_guided, "replace_with_segment", "替换为片段…", "将选中的连续残基替换为可变长度片段（Web 风格一键替换）")
        self._add_drawer_chip(self.sec_guided, "scaffold_motif", "Motif 支架…", "保留选中 Motif 残基，删除周边聚合物并在空隙插入可变片段")
        self._add_drawer_chip(self.sec_guided, "design_around_ligand", "配体口袋…", "围绕结构中的配体构建全新结合蛋白链")
        self._add_drawer_chip(self.sec_guided, "segments/realize", "展开片段…", "按指定或随机种子展开所有可变长度片段")
        self._add_quick_op_chip(self.sec_guided, "segments/collapse", "折叠片段", "一键折叠整个结构中已展开的可变长度片段")
        self._layout.addWidget(self.sec_guided)

        # Section 2: Atoms & chain editing (expanded)
        self.sec_atoms = ToggleSection("原子与链编辑", self, expanded=True, columns=4)
        self._add_drawer_chip(self.sec_atoms, "delete", "删除选中…", "删除当前选中的原子（可选闭合残基编号空缺）", tone="danger")
        self._add_drawer_chip(self.sec_atoms, "chains", "分配链名…", "将选中原子/残基重新分配至指定链 ID")
        self._add_drawer_chip(self.sec_atoms, "combine", "合并会话…", "合并其他会话或直接导入本地 CIF/PDB 结构")
        self._add_quick_op_chip(self.sec_atoms, "reset-residue-ids", "重编号残基", "一键重新编号整个结构的残基序号")
        self._layout.addWidget(self.sec_atoms)

        # Section 3: Chemistry, bonds & restraints (collapsed by default)
        self.sec_chem = ToggleSection("化学、键与约束", self, expanded=False, columns=3)
        self._add_drawer_chip(self.sec_chem, "distance-restraints", "距离约束…", "在恰好 2 个原子间设置或删除目标距离（支持读取 PyMOL 实测距离）")
        self._add_drawer_chip(self.sec_chem, "bonds", "编辑共价键…", "在恰好 2 个原子间添加、更新或删除化学键")
        self._add_drawer_chip(self.sec_chem, "charges", "调整电荷…", "设置或增减所选原子的形式电荷")
        self._add_drawer_chip(self.sec_chem, "protonate", "质子化…", "按指定 pH 对整个结构执行质子化")
        self._add_drawer_chip(self.sec_chem, "internal-coords", "内部坐标…", "启用、关闭或清除所选范围的内部坐标约束")
        self._add_quick_op_chip(self.sec_chem, "bonds/infer-ccd", "CCD 推断键", "使用 CCD 字典为整个结构推断化学键")
        self._add_quick_op_chip(self.sec_chem, "conditions/reset", "重置全部条件", "清除整个结构的所有设计条件（将弹出确认）", tone="danger")
        self._layout.addWidget(self.sec_chem)

        # Inline drawer
        self._init_drawer("结构操作参数")
        self._sync_chip_checks()
        self._render()

    def _add_drawer_chip(self, section: ToggleSection, mode_id: str, label: str, tooltip: str, *, tone: str = ""):
        btn = ActionChipButton(label, section.body, checkable=True, tone=tone)
        btn.setToolTip(tooltip)
        btn.clicked.connect(lambda _c=False, mid=mode_id: self._toggle_mode(mid))
        section.add_chip(btn)
        self._drawer_chips[mode_id] = btn

    def _add_quick_op_chip(self, section: ToggleSection, op_id: str, label: str, tooltip: str, *, tone: str = ""):
        btn = ActionChipButton(label, section.body, tone=tone)
        btn.setToolTip(tooltip)
        btn.clicked.connect(lambda _c=False, oid=op_id: self.quickOperationRequested.emit(oid, {}))
        section.add_chip(btn)
        self.quick_ops[op_id] = btn

    def _on_hidden_combo_changed(self, *_):
        op = self.operation_combo.currentData()
        if op and op != self._active_mode:
            self._active_mode = op
            self._drawer_open = True
            if self._drawer_frame is not None:
                self._drawer_frame.show()
            self._sync_chip_checks()
            self._render()

    def _toggle_mode(self, mode_id: str):
        if self._drawer_open and self._active_mode == mode_id:
            self._close_drawer()
            return
        self.select_mode(mode_id)

    def select_mode(self, mode_id: str):
        self._active_mode = mode_id
        self._drawer_open = True
        idx = self.operation_combo.findData(mode_id)
        if idx >= 0:
            with QtCore.QSignalBlocker(self.operation_combo):
                self.operation_combo.setCurrentIndex(idx)
        if self._drawer_frame is not None:
            self._drawer_frame.show()
        self._sync_chip_checks()
        self._render()
        self.activeFormChanged.emit(mode_id, self.current_action_label())

    def _close_drawer(self):
        self._drawer_open = False
        super()._close_drawer()
        self._sync_chip_checks()
        self.activeFormChanged.emit("", "应用结构操作")

    def _sync_chip_checks(self):
        active = self._active_mode if self._drawer_open else ""
        for mode_id, btn in self._drawer_chips.items():
            with QtCore.QSignalBlocker(btn):
                btn.setChecked(mode_id == active)

    def is_guided_workflow(self) -> bool:
        return self._active_mode in _GUIDED_WORKFLOW_MODES

    def is_destructive_active(self) -> bool:
        return self._drawer_open and self._active_mode == "delete"

    def current_action_label(self) -> str:
        return _OP_ACTION_LABELS.get(self._active_mode, "应用结构操作")

    def guided_workflow_spec(self) -> tuple[str, dict]:
        mode = self._active_mode
        fields = self._fields
        if mode == "replace_with_segment":
            lo = _numeric_value(fields["minimum"], "最小残基数")
            hi = _numeric_value(fields["maximum"], "最大残基数")
            if hi < lo:
                raise ValueError("最大残基数不能小于最小残基数。")
            return mode, {"minimum": int(lo), "maximum": int(hi)}
        if mode == "scaffold_motif":
            unindexed = fields["scaffold_mode"].currentData() == "unindexed"
            spread = float(_numeric_value(fields["spread"], "长度浮动比例")) / 100.0
            payload = {
                "unindexed": unindexed,
                "spread": spread,
                "sidechains_only": bool(fields["sidechains_only"].isChecked()),
            }
            if unindexed:
                lo = _numeric_value(fields["total_min"], "最小总长")
                hi = _numeric_value(fields["total_max"], "最大总长")
                if hi < lo:
                    raise ValueError("最大总长不能小于最小总长。")
                payload["total_min"] = int(lo)
                payload["total_max"] = int(hi)
            return mode, payload
        if mode == "design_around_ligand":
            lo = _numeric_value(fields["minimum"], "最小残基数")
            hi = _numeric_value(fields["maximum"], "最大残基数")
            if hi < lo:
                raise ValueError("最大残基数不能小于最小残基数。")
            return mode, {
                "minimum": int(lo),
                "maximum": int(hi),
                "pose_fixed": bool(fields["pose_fixed"].currentData()),
                "remove_protein": bool(fields["remove_protein"].isChecked()),
                "chain_type": fields["chain_type"].currentData(),
            }
        raise ValueError(f"当前模式「{mode}」不是引导式批量流程。")

    def set_measured_distance(self, distance: float) -> None:
        if self._active_mode == "distance-restraints" and "distance" in self._fields:
            self._fields["distance"].setValue(float(distance))

    def set_selection_context(
        self,
        *,
        atom_count: int = 0,
        residue_count: int = 0,
        chain_count: int = 0,
        chains=(),
        has_ligands: bool = False,
    ) -> None:
        self._selection_ctx = {
            "atom_count": int(atom_count),
            "residue_count": int(residue_count),
            "chain_count": int(chain_count),
            "chains": tuple(chains or ()),
            "has_ligands": bool(has_ligands),
        }
        self._refresh_scope_pill()

    def _refresh_scope_pill(self):
        ctx = self._selection_ctx
        n_atoms = ctx["atom_count"]
        n_res = ctx["residue_count"]
        mode = self._active_mode
        if mode in ("bonds", "distance-restraints"):
            if n_atoms == 2:
                self.scope_pill.set_state("✓ 已选 2 个原子 · 可直接设置键或距离约束", "good")
            else:
                self.scope_pill.set_state(f"⚠ 需要恰好选择 2 个原子（当前已选 {n_atoms} 个原子）", "warn")
        elif mode == "segments":
            new_chain = "new_chain" in self._fields and bool(self._fields["new_chain"].currentData())
            if new_chain:
                self.scope_pill.set_state("ℹ 新建独立链 · 无需选择原子", "info")
            elif n_atoms >= 1:
                self.scope_pill.set_state(f"✓ 已选 {n_res} 残基（{n_atoms} 原子）· 将按首/末原子锚定插入", "good")
            else:
                self.scope_pill.set_state("⚠ 原位插入请先选择锚点原子或残基，或切换为「新建链」", "warn")
        elif mode in ("replace_with_segment", "scaffold_motif"):
            if n_res >= 1:
                self.scope_pill.set_state(f"✓ 已选 {n_res} 个残基（{n_atoms} 原子）", "good")
            else:
                self.scope_pill.set_state("⚠ 请先在 PyMOL 中选择目标残基", "warn")
        elif mode == "design_around_ligand":
            if ctx["has_ligands"]:
                self.scope_pill.set_state("✓ 检测到非水配体（HETATM）· 可构建从头结合蛋白", "good")
            else:
                self.scope_pill.set_state("⚠ 当前结构未检测到非水配体（HETATM）原子", "warn")
        elif mode in ("protonate", "segments/realize", "combine"):
            self.scope_pill.set_state("ℹ 作用于整个结构（忽略当前原子选择）", "info")
        elif mode in ("delete", "chains", "charges", "internal-coords", "internal-coords/clear-targets"):
            if n_atoms >= 1:
                self.scope_pill.set_state(f"✓ 已选 {n_res} 残基（{n_atoms} 原子）· 按主面板范围生效", "good")
            else:
                self.scope_pill.set_state("⚠ 请先选择要编辑的原子或残基", "warn")
        else:
            self.scope_pill.set_state(f"当前已选 {n_res} 残基（{n_atoms} 原子）", "neutral")

    def configure(self, capabilities: dict):
        self._capabilities = dict(capabilities or {})
        self._render()

    def set_structure(self, summary: dict):
        self._summary = dict(summary or {})
        segs = self._summary.get("segments") or []
        self.sec_guided.set_badge(f"{len(segs)} 段" if segs else "")
        restraints = self._summary.get("condition_editors", {}).get("restraints", [])
        self.sec_chem.set_badge(f"{len(restraints)} 约束" if restraints else "")

    def set_sessions(self, sessions: list[tuple[str, str]]):
        self._sessions = list(sessions or [])
        if self._active_mode == "combine" and "sessions" in self._fields:
            selected = {item.data(QtCore.Qt.UserRole) for item in self._fields["sessions"].selectedItems()}
            self._render()
            for index in range(self._fields["sessions"].count()):
                item = self._fields["sessions"].item(index)
                item.setSelected(item.data(QtCore.Qt.UserRole) in selected)

    def _render(self, *_):
        self._new_form()
        mode = self._active_mode
        if self._drawer_title is not None:
            self._drawer_title.setText(f"参数 · {self.current_action_label()}")

        if mode == "segments":
            self._add("minimum", "最小残基数", _number({"minimum": 1, "maximum": 10000}, True, 10))
            self._add("maximum", "最大残基数", _number({"minimum": 1, "maximum": 10000}, True, 20))
            ins_mode = self._add("new_chain", "插入位置", SegmentedControl([("所选残基", False), ("新建链", True)]))
            self._add("before", "相对位置", SegmentedControl([("残基前 (N端)", True), ("残基后 (C端)", False)]))
            chain = QtWidgets.QLineEdit()
            chain.setPlaceholderText("留空由服务器分配（≤4 字符）")
            self._add("chain_id", "新链名称", chain)
            self._add("chain_type", "新链类型", _segmented_or_combo(_SEGMENT_CHAIN_TYPES))
            self._note("选中单个原子或整个残基均可：插前取首个原子，插后取末尾原子。")
            ins_mode.currentIndexChanged.connect(self._update_fields)
        elif mode == "replace_with_segment":
            self._add("minimum", "最小残基数", _number({"minimum": 1, "maximum": 10000}, True, 5))
            self._add("maximum", "最大残基数", _number({"minimum": 1, "maximum": 10000}, True, 15))
            self._note("删除当前选中的连续聚合物残基，并在每处空隙自动插入 min–max 可变长度片段。")
        elif mode == "scaffold_motif":
            sc_mode = self._add("scaffold_mode", "支架模式", SegmentedControl([("有索引（按空隙）", "indexed"), ("无索引（总长度）", "unindexed")]))
            spread = _number({"minimum": 0, "maximum": 90}, True, 25)
            spread.setSuffix(" %")
            self._add("spread", "空隙浮动比例", spread)
            self._add("total_min", "最小总长", _number({"minimum": 1, "maximum": 5000}, True, 60))
            self._add("total_max", "最大总长", _number({"minimum": 1, "maximum": 5000}, True, 100))
            sc_only = QtWidgets.QCheckBox("仅固定侧链坐标（释放主链骨架）")
            self._add("sidechains_only", "原子范围", sc_only)
            self._note("自动固定所选 Motif 残基的序列与坐标、删除周边聚合物残基并插入可变片段。")
            sc_mode.currentIndexChanged.connect(self._update_fields)
        elif mode == "design_around_ligand":
            self._add("minimum", "结合蛋白最小长", _number({"minimum": 1, "maximum": 5000}, True, 100))
            self._add("maximum", "结合蛋白最大长", _number({"minimum": 1, "maximum": 5000}, True, 150))
            self._add("pose_fixed", "配体姿态", SegmentedControl([("固定姿态", True), ("自由姿态", False)]))
            drop_cb = QtWidgets.QCheckBox("删除原有蛋白/核酸链（纯从头设计）")
            drop_cb.setChecked(True)
            self._add("remove_protein", "原链处理", drop_cb)
            self._add("chain_type", "新链类型", _segmented_or_combo(_SEGMENT_CHAIN_TYPES))
            self._note("保留所有非水配体（HETATM）并固定化学身份，在其周围新建设计链。")
        elif mode == "segments/realize":
            seed = QtWidgets.QLineEdit()
            seed.setPlaceholderText("留空使用随机种子；填写非负整数可复现")
            self._add("seed", "随机种子（可选）", seed)
        elif mode == "delete":
            self._add("close_residue_gaps", "残基编号", SegmentedControl([("保留空缺", False), ("闭合空缺", True)]))
            self._note("按主面板选择范围删除原子；可随时点击「撤销」恢复。")
        elif mode == "charges":
            self._add("charge_mode", "电荷操作", SegmentedControl([("设置绝对值", "value"), ("增加 / 减少", "delta")]))
            self._add("charge", "形式电荷", _number({"minimum": -10, "maximum": 10}, True, 0))
            toggle_btn = ActionChipButton("切换显示电荷标签", self._form_widget)
            toggle_btn.setToolTip("在 PyMOL 视图中显示或隐藏非零形式电荷标签")
            toggle_btn.clicked.connect(lambda: self.auxActionRequested.emit("toggle_charges"))
            self._form.addRow("视图辅助", toggle_btn)
        elif mode == "protonate":
            ph_spin = self._add("ph", "pH", _number({"minimum": 0, "maximum": 14, "decimals": 2}, default=7.4))
            preset_row = QtWidgets.QWidget(self._form_widget)
            prow = QtWidgets.QHBoxLayout(preset_row)
            prow.setContentsMargins(0, 0, 0, 0)
            prow.setSpacing(SPACING["xs"])
            for val in (5.0, 7.4, 9.0):
                b = ActionChipButton(f"pH {val:g}", preset_row)
                b.clicked.connect(lambda _c=False, v=val, sp=ph_spin: sp.setValue(v))
                prow.addWidget(b)
            self._form.addRow("常用 pH", preset_row)
            self._note("对整个结构执行质子化，不受当前选择范围限制。")
        elif mode == "chains":
            chain = QtWidgets.QLineEdit()
            chain.setPlaceholderText("1–8 个字符，例如 A 或 B")
            self._add("chain_id", "目标链名称", chain)
        elif mode == "bonds":
            act = self._add("action", "操作", SegmentedControl([("添加 / 更新键", "add"), ("删除键", "remove")]))
            types = self._capabilities.get("bond_types", list(_BOND_LABELS))
            self._add("bond_type", "键类型", _combo([(_BOND_LABELS.get(name, name), name) for name in types]))
            inspect_btn = ActionChipButton("查看已选原子连接键", self._form_widget)
            inspect_btn.setToolTip("列出当前选中原子在 PyMOL 中的所有共价连接")
            inspect_btn.clicked.connect(lambda: self.auxActionRequested.emit("inspect_bonds"))
            self._form.addRow("键检查", inspect_btn)
            self._note("需要恰好选择 2 个不同原子（不扩展到残基或链）。")
            act.currentIndexChanged.connect(self._update_fields)
        elif mode == "distance-restraints":
            act = self._add("action", "操作", SegmentedControl([("设置约束", "set"), ("删除约束", "remove")]))
            dist_row = QtWidgets.QWidget(self._form_widget)
            drow = QtWidgets.QHBoxLayout(dist_row)
            drow.setContentsMargins(0, 0, 0, 0)
            drow.setSpacing(SPACING["xs"])
            dist_spin = _number({"minimum": 0.0001, "maximum": 1000, "decimals": 4}, default=3.0)
            self._fields["distance"] = dist_spin
            drow.addWidget(dist_spin, 1)
            measure_btn = ActionChipButton("读取当前距离", dist_row)
            measure_btn.setToolTip("测量 PyMOL 中所选 2 个原子的当前距离并填入")
            measure_btn.clicked.connect(lambda: self.auxActionRequested.emit("measure_distance"))
            self._fields["measure_btn"] = measure_btn
            drow.addWidget(measure_btn)
            self._form.addRow("距离（Å）", dist_row)
            self._note("需要恰好选择 2 个不同原子（不扩展到残基或链）。")
            act.currentIndexChanged.connect(self._update_fields)
        elif mode in ("internal-coords", "internal-coords/clear-targets"):
            ic_mode = self._add(
                "ic_mode",
                "操作",
                SegmentedControl([("启用约束", "enable"), ("关闭约束", "disable"), ("清除目标", "clear_targets")]),
            )
            if mode == "internal-coords/clear-targets":
                ic_mode.setCurrentIndex(2)
            self._note("使用当前选择与范围；如会丢弃已有目标，由主面板统一确认。")
        elif mode == "combine":
            sessions = QtWidgets.QListWidget()
            sessions.setSelectionMode(QtWidgets.QAbstractItemView.MultiSelection)
            sessions.setMaximumHeight(160)
            for session_id, label in self._sessions:
                item = QtWidgets.QListWidgetItem(str(label))
                item.setData(QtCore.Qt.UserRole, session_id)
                item.setToolTip(session_id)
                sessions.addItem(item)
            self._add("sessions", "其他会话（多选）", sessions)
            local_btn = ActionChipButton("从本地 CIF / PDB 文件合并…", self._form_widget)
            local_btn.setToolTip("选择本地结构文件并自动合并到当前会话")
            local_btn.clicked.connect(lambda: self.guidedWorkflowRequested.emit("combine_local_cif", {}))
            self._form.addRow("本地文件", local_btn)
            self._note("最多同时合并 16 个其他会话。")
        else:
            self._note("点击上方功能按钮以配置或执行结构操作。")

        self._update_fields()
        self._refresh_scope_pill()
        self._finish_form()

    def _update_fields(self, *_):
        mode = self._active_mode
        if mode == "segments":
            new_chain = bool(self._fields["new_chain"].currentData())
            self._fields["before"].setEnabled(not new_chain)
            self._fields["chain_id"].setEnabled(new_chain)
            for key in ("chain_id", "chain_type"):
                widget = self._fields[key]
                widget.setVisible(new_chain)
                lbl = self._form.labelForField(widget)
                if lbl is not None:
                    lbl.setVisible(new_chain)
            self._refresh_scope_pill()
        elif mode == "scaffold_motif":
            unindexed = self._fields["scaffold_mode"].currentData() == "unindexed"
            self._fields["spread"].setVisible(not unindexed)
            lbl_s = self._form.labelForField(self._fields["spread"])
            if lbl_s is not None:
                lbl_s.setVisible(not unindexed)
            for key in ("total_min", "total_max"):
                w = self._fields[key]
                w.setVisible(unindexed)
                lbl = self._form.labelForField(w)
                if lbl is not None:
                    lbl.setVisible(unindexed)
        elif mode == "bonds":
            self._fields["bond_type"].setEnabled(self._fields["action"].currentData() == "add")
        elif mode == "distance-restraints":
            is_set = self._fields["action"].currentData() == "set"
            self._fields["distance"].setEnabled(is_set)
            if "measure_btn" in self._fields:
                self._fields["measure_btn"].setEnabled(is_set)

    def action(self, atom_indices: list[int], scope: str, revision: int) -> tuple[str, dict]:
        operation = self._active_mode
        fields = self._fields
        if operation == "segments":
            minimum = _numeric_value(fields["minimum"], "最小残基数")
            maximum = _numeric_value(fields["maximum"], "最大残基数")
            if maximum < minimum:
                raise ValueError("最大残基数不能小于最小残基数。")
            new_chain = bool(fields["new_chain"].currentData())
            before = bool(fields["before"].currentData())
            payload = {"minimum": minimum, "maximum": maximum, "new_chain": new_chain, "before": before}
            if new_chain:
                chain_id = fields["chain_id"].text().strip()
                if len(chain_id) > 4:
                    raise ValueError("新链名称最多允许 4 个字符。")
                payload["chain_id"] = chain_id or None
                payload["chain_type"] = fields["chain_type"].currentData()
            else:
                # Residue-friendly anchor: allow selecting a single atom OR an entire residue
                atoms = _indices(atom_indices, required=True)
                payload["atom_index"] = atoms[0] if before else atoms[-1]
            return operation, payload
        if operation == "segments/realize":
            text = fields["seed"].text().strip()
            seed = None
            if text:
                try:
                    seed = int(text)
                except ValueError:
                    raise ValueError("随机种子必须是非负整数，或留空。") from None
                if seed < 0:
                    raise ValueError("随机种子不能为负数。")
            return operation, {"seed": seed}
        if operation == "delete":
            return operation, {"atom_indices": _indices(atom_indices),
                               "close_residue_gaps": bool(fields["close_residue_gaps"].currentData())}
        if operation == "charges":
            return operation, {"atom_indices": _indices(atom_indices),
                               fields["charge_mode"].currentData(): _numeric_value(fields["charge"], "电荷")}
        if operation == "protonate":
            return operation, {"ph": _numeric_value(fields["ph"], "pH")}
        if operation == "chains":
            chain_id = fields["chain_id"].text().strip()
            if not chain_id or len(chain_id) > 8:
                raise ValueError("目标链名称必须包含 1–8 个字符。")
            return operation, {"atom_indices": _indices(atom_indices), "chain_id": chain_id}
        if operation in ("bonds", "distance-restraints"):
            atoms = _indices(atom_indices, exact=2)
            action = fields["action"].currentData()
            payload = {"atom1": atoms[0], "atom2": atoms[1], "action": action}
            if operation == "bonds" and action == "add":
                bond_type = fields["bond_type"].currentData()
                if not bond_type:
                    raise ValueError("请先选择服务器支持的键类型。")
                payload["bond_type"] = bond_type
            elif operation == "distance-restraints" and action == "set":
                payload["distance"] = _numeric_value(fields["distance"], "距离")
            return operation, payload
        if operation in ("internal-coords", "internal-coords/clear-targets"):
            ic_mode = fields["ic_mode"].currentData() if "ic_mode" in fields else (
                "clear_targets" if operation == "internal-coords/clear-targets" else "enable"
            )
            payload = _scoped(atom_indices, scope, revision)
            if ic_mode == "clear_targets":
                payload["enabled"] = True
                return "internal-coords/clear-targets", payload
            payload["enabled"] = ic_mode == "enable"
            return "internal-coords", payload
        if operation == "combine":
            session_ids = list(dict.fromkeys(item.data(QtCore.Qt.UserRole) for item in fields["sessions"].selectedItems()))
            if not session_ids or len(session_ids) > 16:
                raise ValueError("请选择 1–16 个其他会话进行合并。")
            return operation, {"session_ids": session_ids}
        if operation == "conditions/reset":
            return operation, {"expected_revision": _revision(revision)}
        if operation in ("segments/collapse", "reset-residue-ids", "undo", "bonds/infer-ccd"):
            return operation, {}
        raise ValueError("请选择有效的结构操作。")
