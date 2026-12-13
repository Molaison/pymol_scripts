"""One location for PyMOL view aids, geometry measurements, and optional Molaison tools."""

from __future__ import annotations

import json
import uuid

from pymol import cmd
from pymol.Qt import QtWidgets

from pymolplugins.ui.interactions import install_wheel_guard
from pymolplugins.ui.panel_style import ErrorBanner, apply_style, thin_scrollbars
from pymolplugins.ui.tokens import SPACING

from . import integrations
from .ui import ActionChipButton, CompactLabel, SegmentedControl, primary

_MEASUREMENT_PREFIX = "rfd4_meas_"


class ViewTools(QtWidgets.QDialog):
    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.contact_groups: list[str] = []
        self.measurement_objects: list[str] = []
        self.setWindowTitle("结构查看与测量工具")
        self.resize(480, 360)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(SPACING["md"], SPACING["md"], SPACING["md"], SPACING["md"])
        layout.setSpacing(SPACING["sm"])

        self.error_banner = ErrorBanner(self)
        layout.addWidget(self.error_banner)

        self.tabs = QtWidgets.QTabWidget(self)
        # Keep `self.tool` alias with identical 0..4 tab indices for backward compatibility
        self.tool = self.tabs
        layout.addWidget(self.tabs, 1)

        # Tab 0: PyMOL Display
        _, disp_form = self._tab_page("显示")
        self.representation = SegmentedControl([
            ("Cartoon", "cartoon"),
            ("Sticks", "sticks"),
            ("Surface", "surface"),
            ("Spheres", "spheres"),
            ("Lines", "lines"),
        ])
        self.visible = QtWidgets.QCheckBox("显示所选表示方式（取消勾选则隐藏）")
        self.visible.setChecked(True)
        self.sequence_view = QtWidgets.QCheckBox("显示 PyMOL 序列条")
        self.sequence_view.setChecked(bool(cmd.get_setting_int("seq_view")))
        self.sequence_view.toggled.connect(lambda value: cmd.set("seq_view", int(value)))
        self.charge_labels = QtWidgets.QCheckBox("显示非零形式电荷标签")
        self.charge_labels.toggled.connect(self._toggle_charge_labels)
        disp_form.addRow("表示方式", self.representation)
        disp_form.addRow(self.visible)
        self.chain_surface_button = QtWidgets.QPushButton("分链表面…")
        self.chain_surface_button.setAutoDefault(False)
        self.chain_surface_button.clicked.connect(
            lambda: self._open_appearance("structure", preset="chain_surface")
        )
        disp_form.addRow(self.chain_surface_button)
        disp_form.addRow(self.sequence_view)
        disp_form.addRow(self.charge_labels)

        # Tab 1: Appearance
        _, app_form = self._tab_page("外观")
        self.color_button = QtWidgets.QPushButton("打开配色预设…")
        self.color_button.setAutoDefault(False)
        self.color_button.clicked.connect(lambda: self._open_appearance("color"))
        self.lighting_button = QtWidgets.QPushButton("打开光照与材质…")
        self.lighting_button.setAutoDefault(False)
        self.lighting_button.clicked.connect(lambda: self._open_appearance("lighting"))
        app_form.addRow("配色", self.color_button)
        app_form.addRow("光照", self.lighting_button)

        # Tab 2: Molaison Contacts
        _, contact_form = self._tab_page("接触")
        self.contacts = QtWidgets.QComboBox()
        self.contacts.addItems(["interchain_basic", "polar_qc", "ligand_contacts", "ligand_quick", "ligand_site"])
        self.partner1 = QtWidgets.QLineEdit("chain A")
        self.partner2 = QtWidgets.QLineEdit("chain B")
        contact_form.addRow("接触预设", self.contacts)
        contact_form.addRow("一侧选择", self.partner1)
        contact_form.addRow("另一侧选择", self.partner2)
        self.contacts.setToolTip("几何接触分析，不是能量评分；选择自动限制在当前对象中。")

        # Tab 3: Sequence selection
        _, seq_form = self._tab_page("按序列选")
        self.sequence = QtWidgets.QLineEdit()
        self.sequence.setPlaceholderText("如 GSG 或 ACDEFG")
        seq_form.addRow("查询序列", self.sequence)
        self.sequence.setToolTip("在当前整个对象内精确匹配；返回命名选择，可直接应用设计条件。")

        # Tab 4: Server Interaction Analysis
        _, srv_form = self._tab_page("服务端分析")
        self.interchain = QtWidgets.QCheckBox("仅分析链间相互作用")
        self.interchain.setChecked(True)
        self.hbond_model = SegmentedControl([("Rosetta", "rosetta"), ("PLIP", "plip")])
        self.hbond_model.setToolTip("使用与 Web 相同的相互作用分析接口；结果保存在主面板的结果详情。")
        srv_form.addRow(self.interchain)
        srv_form.addRow("氢键模型", self.hbond_model)

        # Tab 5: Geometry Measurements (ported from AtomWorks Studio Web)
        meas_page = QtWidgets.QWidget(self)
        meas_layout = QtWidgets.QVBoxLayout(meas_page)
        meas_layout.setContentsMargins(SPACING["sm"], SPACING["sm"], SPACING["sm"], SPACING["sm"])
        meas_layout.setSpacing(SPACING["sm"])
        meas_hint = CompactLabel("在 PyMOL 中选择 2/3/4 个原子（当前选择表达式），点击一键测量：")
        meas_hint.setProperty("role", "muted")
        meas_layout.addWidget(meas_hint)
        btn_row = QtWidgets.QHBoxLayout()
        btn_row.setSpacing(SPACING["xs"])
        self.dist_btn = ActionChipButton("距离 (2 原子)", meas_page)
        self.dist_btn.clicked.connect(lambda: self.measure_geometry("distance"))
        self.angle_btn = ActionChipButton("键角 (3 原子)", meas_page)
        self.angle_btn.clicked.connect(lambda: self.measure_geometry("angle"))
        self.dihedral_btn = ActionChipButton("二面角 (4 原子)", meas_page)
        self.dihedral_btn.clicked.connect(lambda: self.measure_geometry("dihedral"))
        self.clear_meas_btn = ActionChipButton("清除测量", meas_page, tone="danger")
        self.clear_meas_btn.clicked.connect(self.clear_measurements)
        for b in (self.dist_btn, self.angle_btn, self.dihedral_btn, self.clear_meas_btn):
            btn_row.addWidget(b)
        meas_layout.addLayout(btn_row)
        self.meas_list = QtWidgets.QListWidget(meas_page)
        thin_scrollbars(self.meas_list)
        meas_layout.addWidget(self.meas_list, 1)
        self.tabs.addTab(meas_page, "几何测量")

        self.scope = CompactLabel()
        self.scope.setProperty("role", "muted")
        layout.addWidget(self.scope)

        row = QtWidgets.QHBoxLayout()
        row.setSpacing(SPACING["xs"])
        apply_btn = primary(QtWidgets.QPushButton("应用"))
        apply_btn.setAutoDefault(False)
        self.apply_button = apply_btn
        apply_btn.clicked.connect(self.apply)
        row.addWidget(apply_btn)
        undo_btn = QtWidgets.QPushButton("清除接触标记")
        undo_btn.setAutoDefault(False)
        undo_btn.setToolTip("清除本窗口生成的接触组")
        self.undo_button = undo_btn
        undo_btn.clicked.connect(self.undo)
        row.addWidget(undo_btn)
        row.addStretch(1)
        close_btn = QtWidgets.QPushButton("关闭")
        close_btn.setAutoDefault(False)
        close_btn.clicked.connect(self.hide)
        row.addWidget(close_btn)
        layout.addLayout(row)

        self.status = CompactLabel("")
        self.status.setProperty("role", "muted")
        layout.addWidget(self.status)

        self.tabs.currentChanged.connect(self._tool_changed)
        self.visible.toggled.connect(lambda: self._tool_changed(self.tabs.currentIndex()))
        self._tool_changed(0)
        apply_style(self, "rfd4ViewTools")
        install_wheel_guard(self)

    def _tab_page(self, title: str):
        widget = QtWidgets.QWidget(self)
        form = QtWidgets.QFormLayout(widget)
        form.setContentsMargins(SPACING["sm"], SPACING["sm"], SPACING["sm"], SPACING["sm"])
        form.setSpacing(SPACING["xs"])
        self.tabs.addTab(widget, title)
        return widget, form

    def _tool_changed(self, mode: int):
        actions = (
            "显示当前表示" if self.visible.isChecked() else "隐藏当前表示",
            "",
            "计算接触",
            "查找并选择序列",
            "生成相互作用报告",
            "",
        )
        scopes = (
            "当前结构的表示方式 · 序列条影响整个场景",
            "配色针对当前结构 · 光照影响整个场景",
            "在当前结构上创建接触标记",
            "在当前结构中创建 PyMOL 选择",
            "分析当前结构 · 结果写入主面板详情",
            "测量当前选择中的 2/3/4 个原子并在 PyMOL 场景中标注",
        )
        self.scope.setText(scopes[mode])
        self.apply_button.setText(actions[mode])
        self.apply_button.setVisible(bool(actions[mode]))
        self.undo_button.setVisible(mode == 2)

    def _active_display_key(self):
        getter = getattr(self.panel, "active_display_key", None)
        if callable(getter):
            key = getter()
            if key:
                return key
        return getattr(self.panel, "current", None)

    def _resolve_display_object(self, display_key):
        if not display_key:
            raise ValueError("请先打开一个结构。")
        bridge = self.panel.bridge
        if bridge.is_local_only(display_key):
            obj = bridge.objects.get(display_key)
            if not obj or obj not in cmd.get_names("objects"):
                raise ValueError("当前 PyMOL 预览对象已删除，请重新选择候选设计。")
            return obj
        return bridge.assert_current(display_key, allow_rigid_move=True)

    def _toggle_charge_labels(self, checked: bool):
        try:
            self.error_banner.clear()
            obj = self._resolve_display_object(self._active_display_key())
            if checked:
                cmd.label(f"model {obj}", "('%+d' % formal_charge) if formal_charge else ''")
                self.status.setText("已开启形式电荷标签。")
            else:
                cmd.label(f"model {obj}", "''")
                self.status.setText("已隐藏形式电荷标签。")
        except Exception as error:
            self.error_banner.show_message(str(error))

    def measure_geometry(self, kind: str):
        """Measure distance (2 atoms), angle (3 atoms), or dihedral (4 atoms) from current selection."""
        try:
            self.error_banner.clear()
            obj = self._resolve_display_object(self._active_display_key())
            expr = self.panel.selection.text().strip() or "sele"
            if expr == "sele" and "sele" not in cmd.get_names("selections"):
                raise ValueError("请先在 PyMOL 中选择原子（sele）。")
            atoms: list[tuple[int, str]] = []
            cmd.iterate(
                f"({expr}) and model {obj}",
                "out.append((int(ID), f'{chain}:{resn}{resi}.{name}'))",
                space={"out": atoms},
            )
            needed = {"distance": 2, "angle": 3, "dihedral": 4}[kind]
            if len(atoms) != needed:
                raise ValueError(f"测量该几何量需要恰好选择 {needed} 个原子（当前已选 {len(atoms)} 个）。")
            sels = [f"model {obj} and id {aid}" for aid, _ in atoms]
            meas_name = f"{_MEASUREMENT_PREFIX}{kind[:4]}_{uuid.uuid4().hex[:6]}"
            if kind == "distance":
                val = float(cmd.distance(meas_name, sels[0], sels[1]))
                text = f"距离 {atoms[0][1]} — {atoms[1][1]} = {val:.3f} Å"
            elif kind == "angle":
                val = float(cmd.angle(meas_name, sels[0], sels[1], sels[2]))
                text = f"键角 {atoms[0][1]} — {atoms[1][1]} — {atoms[2][1]} = {val:.2f}°"
            else:
                val = float(cmd.dihedral(meas_name, sels[0], sels[1], sels[2], sels[3]))
                text = f"二面角 {atoms[0][1]}…{atoms[3][1]} = {val:.2f}°"
            self.measurement_objects.append(meas_name)
            self.meas_list.addItem(text)
            self.meas_list.scrollToBottom()
            self.status.setText(text)
            return val
        except Exception as error:
            self.error_banner.show_message(str(error))
            return None

    def clear_measurements(self):
        try:
            self.error_banner.clear()
            existing = set(cmd.get_names("objects"))
            for name in self.measurement_objects:
                if name in existing:
                    cmd.delete(name)
            self.measurement_objects.clear()
            self.meas_list.clear()
            self.status.setText("已清除全部几何测量。")
        except Exception as error:
            self.error_banner.show_message(str(error))

    def _open_appearance(self, tab, **options):
        from pymolplugins.core.ui_actions import invoke_ui_action

        try:
            self.error_banner.clear()
            display_key = self._active_display_key()
            source = self._resolve_display_object(display_key)
            invoke_ui_action("show_presets", tab=tab, source=source, **options)
        except Exception as error:
            self.error_banner.show_message(str(error))
            return
        self.hide()

    @staticmethod
    def _check(result):
        if isinstance(result, dict):
            errors = result.get("errors")
            if errors or result.get("ok") is False or result.get("status") in ("failed", "error"):
                raise ValueError(str(errors or result.get("message") or result))

    def apply(self):
        try:
            self.error_banner.clear()
            display_key = self._active_display_key()
            if not display_key:
                raise ValueError("请先打开输入或选择预览结构。")
            mode = self.tabs.currentIndex()
            if mode in (0, 2, 3):
                obj = self._resolve_display_object(display_key)
                if mode == 0:
                    rep = str(self.representation.currentData() or self.representation.currentText())
                    (cmd.show if self.visible.isChecked() else cmd.hide)(rep, "model " + obj)
                elif mode == 2:
                    a, b = self.partner1.text().strip(), self.partner2.text().strip()
                    if (
                        not a
                        or not b
                        or not cmd.count_atoms("(%s) and model %s" % (a, obj))
                        or not cmd.count_atoms("(%s) and model %s" % (b, obj))
                    ):
                        raise ValueError("接触分析两侧均须在当前对象中选中原子。")
                    group, result = integrations.contacts(self.contacts.currentText(), obj, a, b)
                    self._check(result)
                    self.contact_groups.append(group)
                elif mode == 3:
                    if not self.sequence.text().strip():
                        raise ValueError("请输入查询序列。")
                    name, result = integrations.select_sequence(obj, self.sequence.text().strip())
                    self._check(result)
                    if not cmd.count_atoms(name):
                        raise ValueError("未找到匹配序列。")
                    self.panel.selection.setText(name)
                    self.panel.inspect_selection()
            elif mode == 4:
                if self.panel.bridge.is_local_only(display_key):
                    raise ValueError(
                        "当前显示为本地只读候选结构，请先点击「下一轮」转为可编辑会话，"
                        "或切换到服务端会话后再进行服务端相互作用分析。"
                    )
                self.panel.bridge.assert_current(display_key, allow_rigid_move=True)
                api_resolver = getattr(self.panel, "_api_for_session", None)
                api = api_resolver(display_key) if callable(api_resolver) else getattr(self.panel, "api", None)
                if api is None or getattr(api, "closed", False):
                    raise ValueError("当前会话所属服务端节点未连接或已离线，请先重新连接。")
                payload = {
                    "inter_chain_only": self.interchain.isChecked(),
                    "hbond_model": str(self.hbond_model.currentData() or "rosetta"),
                }

                def done(result):
                    self.panel._set_report(json.dumps(result, ensure_ascii=False, indent=2))
                    self.panel.report_toggle.setText("分析详情")
                    self.status.setText("分析完成 · 已写入主面板详情")

                self.panel.request(
                    lambda captured_api=api, sid=display_key, body=payload: captured_api.request(
                        "POST", "/api/sessions/%s/interactions/analyze" % sid, body
                    ),
                    done,
                    "正在分析结构相互作用…",
                    domain="tools",
                )
                return
            else:
                return
            self.status.setText(self.apply_button.text() + " · 完成")
        except Exception as error:
            self.error_banner.show_message(str(error))

    def undo(self):
        try:
            self.error_banner.clear()
            for group in self.contact_groups:
                integrations.clear_contacts(group)
            self.contact_groups.clear()
            self.status.setText("已清除本窗口生成的接触组。")
        except Exception as error:
            self.error_banner.show_message(str(error))
