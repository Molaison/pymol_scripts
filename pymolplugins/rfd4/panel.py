"""Native RFD4 workflow panel: fast local preview, multi-GPU sharding, versioned batches, and live editable condition overlays."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import math
import os
from pathlib import Path
import threading
from typing import Callable, Optional
import uuid
import zipfile

from pymol import cmd
from pymol.Qt import QtCore, QtGui, QtWidgets

from pymolplugins.ui.interactions import confirm_destructive, install_wheel_guard, set_inline_validity
from pymolplugins.ui.panel_style import ErrorBanner, InlineFeedbackBar, apply_style, thin_scrollbars
from pymolplugins.ui.tokens import SPACING

from .bridge import DisplayBridge
from .centroid_marker import MARKER_PREFIX
from .client import ApiClient, ApiError, EndpointPool, redact_secrets
from .contig_bar import ChainSegmentBoard
from .contig_model import build_pymol_selection_expr, range_indices
from .credentials import load_token, purge_all_legacy_token_files, save_token
from .dialogs import ConnectionPoolDialog, RevisionHistoryDialog
from .editors import ConditionEditor, OperationEditor, _label
from .jobs import BatchRun, JobManager, compute_fingerprint, plan_shards, suggest_next_seed
from .preview import ConditionPreview, Layer, find_layers_for_indices, layers_for_view
from .store import (
    ConditionPresetStore,
    RevisionTimeline,
    WorkspaceCacheStore,
    describe_edit_delta,
    extract_preset_from_view,
    load_endpoint_pool,
    sanitize_batch_for_export,
    save_endpoint_pool,
)
from .ui import (
    CompactLabel,
    Disclosure,
    MultiSelectChipGroup,
    SegmentedControl,
    button,
    collapsible,
    menu_button,
    primary,
    section_label,
)
from .recipes import (
    build_ligand_binder_ops,
    build_motif_scaffold_ops,
    build_replace_with_segment_ops,
    build_role_recipe_ops,
    extract_atoms_meta_from_pymol,
    is_polymer_atom,
    is_segment_atom,
    is_water_atom,
)

Signal = getattr(QtCore, "Signal", None) or QtCore.pyqtSignal

_STATUS_TEXT = {
    "pending": "待提交",
    "queued": "排队中",
    "running": "运行中",
    "complete": "已完成",
    "partial": "部分完成",
    "failed": "失败",
    "cancelled": "已取消",
    "stale": "已过期",
}

_BACKGROUND_DOMAINS = frozenset({"poll", "pool_sync"})


def _norm_url(url: str) -> str:
    return str(url or "").strip().rstrip("/")


def _centroid_defaults(structure):
    editors = structure.get("condition_editors", {}).get("centroids", {})
    defaults, unresolved = [], []
    for condition, chains in editors.items():
        if not any(row.get("target") is not None for row in chains):
            continue
        for row in chains:
            if row.get("target") is not None:
                continue
            current = row.get("current")
            if (
                isinstance(current, (list, tuple))
                and len(current) == 3
                and all(isinstance(value, (float, int)) and math.isfinite(value) for value in current)
            ):
                defaults.append({"condition": condition, "chain": row["chain"], "value": list(current)})
            else:
                unresolved.append(row["chain"])
    if unresolved:
        raise ValueError(
            "无法为以下链计算当前质心：%s。请手动设置这些链的目标 XYZ，或清除所有链的质心。"
            % "、".join(unresolved)
        )
    return defaults


def _fmt_clock(ts: float) -> str:
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%H:%M")
    except (ValueError, OSError, OverflowError, TypeError):
        return ""


def _fmt_elapsed(seconds: float) -> str:
    secs = max(0, int(seconds))
    mins, rem = divmod(secs, 60)
    hours, mins = divmod(mins, 60)
    if hours:
        return "%d:%02d:%02d" % (hours, mins, rem)
    return "%02d:%02d" % (mins, rem)


class _StatusAdapter:
    """Thin facade keeping ``panel.status.setText`` / ``set_error`` working with InlineFeedbackBar."""

    def __init__(self, feedback_bar: InlineFeedbackBar, error_banner: ErrorBanner):
        self._bar = feedback_bar
        self._error = error_banner
        self._text = ""

    def setText(self, text):
        self._text = str(text or "")
        self._bar.status.setText(self._text)
        if self._text:
            self._bar.status.setProperty("role", "muted")

    def text(self):
        return self._text

    def setToolTip(self, text):
        self._bar.status.setToolTip(str(text or ""))

    def set_error(self, error=True):
        if error and self._text:
            self._error.show_message(self._text)
            self._bar.status.setText("")
        elif not error:
            self._error.clear()


class _EditStack(QtWidgets.QStackedWidget):
    """Only the visible advanced form contributes to scroll content height."""

    def __init__(self):
        super().__init__()
        self.layout().setSizeConstraint(QtWidgets.QLayout.SetNoConstraint)
        self.currentChanged.connect(self.updateGeometry)

    def sizeHint(self):
        page = self.currentWidget()
        return page.sizeHint() if page else super().sizeHint()

    def minimumSizeHint(self):
        page = self.currentWidget()
        return page.minimumSizeHint() if page else super().minimumSizeHint()


class WorkflowPanel(QtWidgets.QWidget):
    finished = Signal(int, object, object)

    def __init__(
        self,
        parent=None,
        *,
        settings: Optional[QtCore.QSettings] = None,
        cache_root: Optional[Path] = None,
        token_loader: Optional[Callable[[str], str]] = None,
        token_saver: Optional[Callable[[str, str], None]] = None,
        auto_connect: bool = True,
    ):
        super().__init__(parent)
        self.settings = settings if settings is not None else QtCore.QSettings("Molaison", "RFD4Studio")
        self._cache_root = Path(cache_root) if cache_root is not None else None
        self._custom_token_loader = token_loader
        self._custom_token_saver = token_saver
        self._auto_connect_enabled = bool(auto_connect)
        self._token_loader = token_loader or load_token
        self._token_saver = token_saver or save_token
        self._memory_tokens: dict[str, str] = {}

        self.api: Optional[ApiClient] = None
        self.pool = EndpointPool()
        self.capabilities = {}
        self.bridge = DisplayBridge()
        self.preview = ConditionPreview(self.bridge)
        self.preview_layers: tuple[Layer, ...] = ()
        self._chips_initialized = False
        self.sessions: dict[str, dict] = {}
        self.current: Optional[str] = None
        self._active_local_key: Optional[str] = None
        self._last_loaded_candidate_key: Optional[tuple[str, str, int]] = None
        self._workspace_endpoint_url: str = ""
        self._batch_ref_cifs: dict[str, str] = {}

        # Multi-GPU / Multi-Batch manager & persistence
        self.job_manager = JobManager()
        self.timeline = RevisionTimeline()
        self.preset_store = ConditionPresetStore(base_dir=self._cache_root)
        self.cache_store: Optional[WorkspaceCacheStore] = None
        self.batches: dict[str, list[Optional[str]]] = {}

        # Non-blocking domain-scoped async tracking with connection generation guard
        self._callbacks: dict[int, tuple] = {}
        self._request_id = 0
        self._connection_gen = 0
        self._closed = False
        self._busy_domains: set[str] = set()
        self._domain_seq: dict[str, int] = {}
        self._applying_result = 0
        self._polling = False
        self._tools = None
        self._revision_dialog = None
        self._trajectory = None
        self.last_error = None
        self._last_live_selection_sig = None
        self._seen_sele = ()
        self._board_bound = False
        self._selection_contexts = {}
        self._preview_user_closed = False
        self._charges_shown = False

        self.finished.connect(self._finish_request)

        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(1500)
        self.timer.timeout.connect(self.poll_jobs)

        self.selection_timer = QtCore.QTimer(self)
        self.selection_timer.setInterval(150)
        self.selection_timer.timeout.connect(self._poll_live_selection)

        self._build()
        apply_style(self, "rfd4Workspace")
        install_wheel_guard(self)
        if self._custom_token_saver is None:
            self._purge_legacy_credentials([])
        self._set_ready()
        if auto_connect:
            QtCore.QTimer.singleShot(0, self._restore_connection)

    @property
    def _busy(self) -> bool:
        return bool({"primary", "connect"} & self._busy_domains)

    @property
    def job_active(self) -> bool:
        return self.job_manager.active_summary().get("active_shards", 0) > 0

    def active_display_key(self) -> Optional[str]:
        """Return the currently displayed PyMOL object key (local preview or active input session)."""
        return self._active_local_key or self.current

    # ------------------------------------------------------------------ UI setup

    def _build(self):
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(SPACING["sm"], SPACING["sm"], SPACING["sm"], SPACING["sm"])
        root.setSpacing(SPACING["sm"])

        connection = QtWidgets.QHBoxLayout()
        connection.setSpacing(SPACING["xs"])
        self.connection_label = CompactLabel("● 未连接")
        connection.addWidget(self.connection_label, 1)
        self.connect_button = button("连接 RFD4 Studio…", self.connection_dialog, connection)
        self.connect_button.setProperty("role", "primary")
        root.addLayout(connection)

        self.error_banner = ErrorBanner(self)
        root.addWidget(self.error_banner)

        self.offline_hint = QtWidgets.QLabel("连接后可打开结构、并行多卡生成或恢复历史批次。")
        self.offline_hint.setWordWrap(True)
        root.addWidget(self.offline_hint)
        self.offline_space = QtWidgets.QWidget()
        root.addWidget(self.offline_space, 1)

        # Top active object bar
        self.active_row = QtWidgets.QWidget()
        active = QtWidgets.QHBoxLayout(self.active_row)
        active.setContentsMargins(0, 0, 0, 0)
        active.setSpacing(SPACING["xs"])
        self.object_combo = QtWidgets.QComboBox()
        self.object_combo.setToolTip("当前输入 / 结果对象（本地秒切，不重复请求服务端）")
        self.object_combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.object_combo.setMinimumContentsLength(12)
        self.object_combo.activated.connect(self._choose_session)
        active.addWidget(self.object_combo, 1)

        self.preview_button = QtWidgets.QPushButton("条件图层")
        self.preview_button.setAutoDefault(False)
        self.preview_button.setCheckable(True)
        self.preview_button.setToolTip("常驻叠加显示并直接编辑已应用条件（不克隆副本，不锁定编辑）")
        self.preview_button.toggled.connect(self._toggle_condition_preview)
        active.addWidget(self.preview_button)

        self.tools_button = button("查看工具", self.open_tools, active)
        root.addWidget(self.active_row)

        # Anti-Mode-Error read-only candidate banner
        self.readonly_notice = QtWidgets.QFrame(self)
        self.readonly_notice.setObjectName("readOnlyNotice")
        ro_row = QtWidgets.QHBoxLayout(self.readonly_notice)
        ro_row.setContentsMargins(SPACING["sm"], SPACING["xs"], SPACING["sm"], SPACING["xs"])
        ro_row.setSpacing(SPACING["xs"])
        self.readonly_label = CompactLabel("正在预览只读候选设计")
        ro_row.addWidget(self.readonly_label, 1)
        ro_back = button("返回输入", self._return_to_active_input, ro_row)
        ro_back.setProperty("role", "chip")
        self.readonly_notice.hide()
        root.addWidget(self.readonly_notice)

        self._build_preview(root)

        self.tabs = QtWidgets.QTabWidget()
        root.addWidget(self.tabs, 1)
        self._build_input()
        self._build_edit()
        self._build_generate()
        self._build_results()

        for widget in (self.backend, self.thinking):
            widget.currentIndexChanged.connect(self._on_generation_params_changed)
        for widget in (self.samples, self.backbone_k, self.latent_k, self.partial_percent, self.trajectory_stride):
            widget.valueChanged.connect(self._on_generation_params_changed)
        self.seed.textChanged.connect(self._on_generation_params_changed)
        self.partial.toggled.connect(self._on_generation_params_changed)
        self.save_trajectory.toggled.connect(self._on_generation_params_changed)
        self.auto_all_backends.toggled.connect(self._on_generation_params_changed)
        self.backend_chips.selectionChanged.connect(self._on_backend_chips_changed)

        # Zero-layout-shift feedback bar + compact task drawer
        self.feedback_bar = InlineFeedbackBar(self, cancel_text="取消全部", on_cancel=self.cancel_all_jobs)
        root.addWidget(self.feedback_bar)
        self.status = _StatusAdapter(self.feedback_bar, self.error_banner)
        self.cancel_button = self.feedback_bar.cancel_button

        footer = QtWidgets.QHBoxLayout()
        footer.setSpacing(SPACING["xs"])
        self.queue_summary = CompactLabel("空闲")
        self.queue_summary.setProperty("role", "muted")
        footer.addWidget(self.queue_summary, 1)

        task_details = self.task_details = QtWidgets.QWidget()
        task = QtWidgets.QHBoxLayout(task_details)
        task.setContentsMargins(0, 0, 0, 0)
        task.setSpacing(SPACING["xs"])
        self.recover_endpoint = QtWidgets.QComboBox(task_details)
        self.recover_endpoint.setToolTip("选择要查询历史任务的算力节点")
        self.recover_endpoint.hide()
        task.addWidget(self.recover_endpoint)
        self.job_id = QtWidgets.QLineEdit()
        self.job_id.setPlaceholderText("按 32 位任务 ID 找回历史任务")
        self.job_id.setToolTip("完整任务 ID；断线后查询原任务，不会重新提交")
        task.addWidget(self.job_id, 1)
        self.recover_button = button("查询", self.recover_job, task)
        self.task_toggle = Disclosure("任务找回", task_details)
        footer.addWidget(self.task_toggle)
        root.addLayout(footer)
        root.addWidget(task_details)
        self.setMinimumWidth(420)

    def _build_preview(self, root):
        """Build the unified live editable Condition Layers pane (no read-only mode)."""
        self.preview_pane = QtWidgets.QWidget()
        body = QtWidgets.QVBoxLayout(self.preview_pane)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(SPACING["xs"])

        header = QtWidgets.QHBoxLayout()
        self.preview_status = CompactLabel()
        header.addWidget(self.preview_status, 1)
        self.layer_edit_btn = button("编辑", self._edit_selected_layer, header)
        self.layer_edit_btn.setProperty("role", "compact")
        self.layer_edit_btn.setToolTip("跳转到编辑页并定位到此条件")
        self.layer_toggle_btn = button("隐/显", self._toggle_selected_layer_visibility, header)
        self.layer_toggle_btn.setProperty("role", "compact")
        self.layer_toggle_btn.setToolTip("切换该条件图层在 3D 中的显示或隐藏")
        self.layer_delete_btn = button("删除", self._delete_selected_layer, header)
        self.layer_delete_btn.setProperty("role", "compact")
        self.layer_delete_btn.setToolTip("直接删除所选条件（无需切换模式）")
        self.show_all_layers = button("概览", self._show_all_preview_layers, header)
        self.show_all_layers.setProperty("role", "compact")
        self.show_all_layers.setToolTip("恢复全条件概览视图")
        body.addLayout(header)

        self.annotation_tree = QtWidgets.QTreeWidget()
        self.annotation_tree.setObjectName("conditionPreview")
        self.annotation_tree.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.annotation_tree.setHeaderLabels(["条件图层（单击聚焦并联动编辑）", "范围 / 值"])
        self.annotation_tree.setToolTip("单击：3D 高亮并同步编辑表单；双击：载入 PyMOL 选择；右键：隐藏/删除。")
        self.annotation_tree.setRootIsDecorated(True)
        self.annotation_tree.setUniformRowHeights(True)
        self.annotation_tree.setMinimumHeight(96)
        self.annotation_tree.setMaximumHeight(176)
        self.annotation_tree.header().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.annotation_tree.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.annotation_tree.customContextMenuRequested.connect(self._layer_context_menu)
        self.annotation_tree.currentItemChanged.connect(self._preview_layer_changed)
        self.annotation_tree.itemDoubleClicked.connect(self.select_annotation)
        body.addWidget(self.annotation_tree)
        thin_scrollbars(self.annotation_tree)
        root.addWidget(self.preview_pane)
        self.preview_pane.hide()

    def _page(self, label):
        content = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(content)
        layout.setContentsMargins(0, SPACING["sm"], 0, SPACING["xs"])
        layout.setSpacing(SPACING["sm"])
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setWidget(content)
        thin_scrollbars(scroll)
        self.tabs.addTab(scroll, label)
        return layout

    def _build_input(self):
        layout = self._page("1 输入")
        open_row = QtWidgets.QHBoxLayout()
        open_row.setSpacing(SPACING["xs"])
        self.import_button = primary(button("打开 CIF…", self.import_file, open_row))
        self.import_button.setToolTip("立即在 PyMOL 本地预览，同时后台同步到服务端（保留设计条件）")
        restore = button("恢复会话…", self.restore_session_history, open_row)
        restore.setToolTip("单窗口主从视图恢复工作区历史结构或旧会话")
        layout.addLayout(open_row)

        examples = QtWidgets.QHBoxLayout()
        examples.setSpacing(SPACING["xs"])
        self.example_combo = QtWidgets.QComboBox()
        self.example_combo.setToolTip("设计示例")
        examples.addWidget(self.example_combo, 1)
        self.example_button = button("加载示例", self.import_example, examples)
        layout.addLayout(examples)

        import_options = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(import_options)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(SPACING["xs"])
        self.parse_preset = SegmentedControl([
            ("最小化（原始）", "minimal", "保留原始结构，不做额外清理"),
            ("RCSB 标准", "rcsb", "按 RCSB/生物组装体规则标准化"),
        ])
        self.assembly = QtWidgets.QLineEdit("1")
        self.model = QtWidgets.QSpinBox()
        self.model.setRange(-1, 9999)
        self.model.setValue(-1)
        self.model.setSpecialValueText("自动")
        self.remove_waters = QtWidgets.QCheckBox("去水")
        self.hydrogen = SegmentedControl([
            ("保留氢", "keep"),
            ("移除氢", "remove"),
        ])
        form.addRow("解析模式", self.parse_preset)
        form.addRow("组装体", self.assembly)
        form.addRow("模型", self.model)
        form.addRow(self.remove_waters)
        form.addRow("氢策略", self.hydrogen)
        collapsible("导入选项", import_options, layout)

        native = QtWidgets.QWidget()
        native_layout = QtWidgets.QVBoxLayout(native)
        native_layout.setContentsMargins(0, 0, 0, 0)
        native_layout.setSpacing(SPACING["xs"])
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(SPACING["xs"])
        self.native_object = QtWidgets.QComboBox()
        row.addWidget(self.native_object, 1)
        button("刷新", self.refresh_objects, row)
        native_layout.addLayout(row)
        native_button = button("导入对象", self.import_object, native_layout)
        native_button.setToolTip("仅导入 state 1 的结构，需要重新设置设计条件。\n保留已有条件请打开原始注释 CIF。")
        collapsible("使用已有 PyMOL 对象", native, layout)

        self.input_summary = CompactLabel()
        self.input_summary.setProperty("role", "muted")
        layout.addWidget(self.input_summary)
        layout.addStretch()

    def _build_edit(self):
        layout = self._page("2 编辑")
        self.edit_page = layout.parentWidget()
        self._build_selection_row(layout)
        self._build_board(layout)
        advanced = QtWidgets.QWidget()
        self.advanced_edit_section = collapsible("高级条件与化学编辑", advanced, layout)
        self.advanced_edit_section.setProperty("role", "sectionToggle")
        self.advanced_edit_section.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        self._build_advanced_edit(advanced)

        row = QtWidgets.QHBoxLayout()
        row.setSpacing(SPACING["xs"])
        button("撤销", lambda: self.edit_operation("undo", {}), row)
        button("验证输入", self.validate_input, row)
        button("版本与预设…", self.open_revision_history, row)
        self.edit_menu_button = menu_button("更多", row)
        self.edit_menu_button.menu().addAction("刷新当前选择", self.inspect_selection)
        self.edit_menu_button.menu().addAction("强制从服务端重载显示", self.reload_view)
        layout.addLayout(row)
        layout.addStretch()

    def _build_selection_row(self, layout):
        # Selection expression + clear + segmented scope (no dropdown)
        selection_form = QtWidgets.QHBoxLayout()
        selection_form.setSpacing(SPACING["xs"])
        self.selection = QtWidgets.QLineEdit("sele")
        self.selection.setPlaceholderText("PyMOL 选择，如 sele 或 chain A")
        self.selection.setToolTip("PyMOL 选择表达式；面板自动实时统计选中的残基与已有条件")
        self.selection.textChanged.connect(self._selection_text_changed)
        selection_form.addWidget(self.selection, 1)

        self.clear_selection_button = button("清空", self._clear_selection, selection_form)
        self.clear_selection_button.setProperty("role", "chip")
        self.clear_selection_button.setToolTip("清空当前 PyMOL 选择（sele）")

        self.scope = SegmentedControl([
            ("原子", "atom", "仅作用于所选原子"),
            ("残基", "residue", "自动扩展到整个残基"),
            ("链", "chain", "自动扩展到整条链"),
        ])
        self.scope.setCurrentIndex(1)
        self.scope.currentIndexChanged.connect(lambda *_: self._refresh_live_selection(force=True))
        selection_form.addWidget(self.scope)
        layout.addLayout(selection_form)

    def _build_board(self, layout):
        self.contig_board = ChainSegmentBoard()
        self._brush_timer = QtCore.QTimer(self)
        self._brush_timer.setSingleShot(True)
        self._brush_timer.setInterval(50)
        self._brush_timer.timeout.connect(lambda: self._select_contig(commit=False))
        self.contig_board.rangeChanged.connect(self._queue_brush)
        self.contig_board.rangeCommitted.connect(self._select_contig)
        self.contig_board.blockSelected.connect(self._select_contig)
        self.contig_board.editRequested.connect(self._edit_contig)
        self.contig_board.errorOccurred.connect(self._error)
        layout.addWidget(self.contig_board)

    def _build_advanced_edit(self, advanced):
        layout = QtWidgets.QVBoxLayout(advanced)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING["sm"])
        editor_header = QtWidgets.QHBoxLayout()
        editor_header.setSpacing(SPACING["sm"])
        self.edit_mode = SegmentedControl([
            ("设计条件", 0, "一键设置约束、二级结构、相互作用与分组"),
            ("结构操作", 1, "插入/替换片段、Motif 支架、配体口袋与化学编辑"),
        ])
        editor_header.addWidget(self.edit_mode)
        self.selection_summary = CompactLabel("未选择原子")
        self.selection_summary.setProperty("role", "muted")
        editor_header.addWidget(self.selection_summary, 1)
        layout.addLayout(editor_header)

        self.edit_stack = _EditStack()
        self.conditions = ConditionEditor()
        self.conditions.sec_core.set_expanded(False)
        self.operations = OperationEditor()
        self.edit_stack.addWidget(self.conditions)
        self.edit_stack.addWidget(self.operations)
        self.edit_mode.currentIndexChanged.connect(self.edit_stack.setCurrentIndex)
        self.edit_mode.currentIndexChanged.connect(self._open_advanced_edit)
        self.edit_mode.currentIndexChanged.connect(self._sync_apply_button)
        self.conditions.quickApplyRequested.connect(self._on_quick_condition)
        self.conditions.quickRecipeRequested.connect(self._on_quick_recipe)
        self.conditions.removeConditionRequested.connect(self._on_remove_selection_condition)
        self.conditions.activeFormChanged.connect(lambda *_: self._sync_apply_button())
        self.operations.quickOperationRequested.connect(self._on_quick_operation)
        self.operations.guidedWorkflowRequested.connect(self._on_guided_workflow)
        self.operations.auxActionRequested.connect(self._on_aux_action)
        self.operations.activeFormChanged.connect(lambda *_: self._sync_apply_button())
        layout.addWidget(self.edit_stack)

        self.apply_button = primary(button("应用条件", self.apply_edit, layout))

    def _open_advanced_edit(self):
        self.advanced_edit_section.setChecked(True)

    def _build_generate(self):
        layout = self._page("3 生成")
        self.generate_summary = CompactLabel("未打开输入")
        self.generate_summary.setProperty("role", "muted")
        layout.addWidget(self.generate_summary)

        form = QtWidgets.QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(SPACING["xs"])
        # Keep hidden backend combo synced internally for backward compatibility (avoid conflict with multi-GPU chips)
        self.backend = QtWidgets.QComboBox(self)
        self.backend.activated.connect(self._remember_backend)
        self.backend.hide()

        self.thinking = SegmentedControl([
            ("低", "low"),
            ("中", "medium"),
            ("高", "high"),
        ])
        self.thinking.setCurrentIndex(1)
        self.samples = QtWidgets.QSpinBox()
        self.samples.setRange(1, 128)
        self.samples.setValue(4)
        self.seed = QtWidgets.QLineEdit("42")
        form.addRow("Thinking", self.thinking)
        form.addRow("设计总数", self.samples)
        layout.addLayout(form)

        # Multi-GPU / Multi-Endpoint parallel backend selection
        layout.addWidget(section_label("多卡 / 多节点并行调度"))
        self.auto_all_backends = QtWidgets.QCheckBox("自动并行使用全部已连接后端")
        self.auto_all_backends.setChecked(True)
        self.auto_all_backends.setToolTip(
            "启用后自动将本批设计均匀拆分到所有已连接 GPU/后端，分片并发运行并流式汇总结果。"
        )
        layout.addWidget(self.auto_all_backends)
        self.backend_chips = MultiSelectChipGroup(columns=3)
        layout.addWidget(self.backend_chips)
        self.shard_plan_label = CompactLabel("")
        self.shard_plan_label.setProperty("role", "muted")
        layout.addWidget(self.shard_plan_label)

        seed_row = QtWidgets.QHBoxLayout()
        seed_row.setSpacing(SPACING["xs"])
        self.auto_seed = QtWidgets.QCheckBox("提交后自动递增 Seed")
        self.auto_seed.setChecked(True)
        self.auto_seed.setToolTip("防止连续点击生成时使用相同 Seed 产出重复批次")
        seed_row.addWidget(self.auto_seed, 1)
        self.bump_seed_button = button("换新 Seed", self._bump_seed, seed_row)
        self.bump_seed_button.setProperty("role", "chip")
        layout.addLayout(seed_row)

        self.save_trajectory = QtWidgets.QCheckBox("保存轨迹")
        self.save_trajectory.setToolTip("保留全原子 x1 预测帧；增加解码时间与存储占用")
        layout.addWidget(self.save_trajectory)

        advanced = QtWidgets.QWidget()
        sampling = QtWidgets.QFormLayout(advanced)
        sampling.setContentsMargins(0, 0, 0, 0)
        sampling.setSpacing(SPACING["xs"])
        sampling.addRow("Seed", self.seed)
        self.backbone_k = QtWidgets.QDoubleSpinBox()
        self.backbone_k.setRange(1, 20)
        self.backbone_k.setDecimals(1)
        self.backbone_k.setSingleStep(0.1)
        self.latent_k = QtWidgets.QDoubleSpinBox()
        self.latent_k.setRange(1, 6)
        self.latent_k.setDecimals(1)
        self.latent_k.setSingleStep(0.1)
        self.partial = QtWidgets.QCheckBox("Partial diffusion")
        self.partial_percent = QtWidgets.QDoubleSpinBox()
        self.partial_percent.setRange(1, 100)
        self.partial_percent.setValue(70)
        self.partial_percent.setSuffix(" %")
        self.partial_percent.setEnabled(False)
        self.partial.toggled.connect(self.partial_percent.setEnabled)
        sampling.addRow("Backbone K", self.backbone_k)
        sampling.addRow("Latent K", self.latent_k)
        sampling.addRow(self.partial)
        sampling.addRow("扩散轨迹比例", self.partial_percent)
        self.trajectory_stride = QtWidgets.QSpinBox()
        self.trajectory_stride.setRange(1, 1000)
        self.trajectory_stride.setValue(10)
        self.trajectory_stride.setEnabled(False)
        self.save_trajectory.toggled.connect(self.trajectory_stride.setEnabled)
        sampling.addRow("轨迹保存间隔（步）", self.trajectory_stride)
        self.sampling_toggle = collapsible("高级采样", advanced, layout)

        self.generate_button = primary(button("验证并并行生成", self.generate, layout))
        self.generate_button.setToolTip(
            "提交后不阻塞面板，可继续切换结构或发起新批次；旧任务结果一律保留在对应批次中。"
        )
        # Placed below the primary CTA so showing/hiding never causes Layout Shift on the submit button!
        self.duplicate_hint = CompactLabel("")
        self.duplicate_hint.hide()
        layout.addWidget(self.duplicate_hint)
        layout.addStretch()

    def _build_results(self):
        layout = self._page("4 结果")

        filter_row = QtWidgets.QHBoxLayout()
        filter_row.setSpacing(SPACING["xs"])
        self.result_filter = QtWidgets.QLineEdit()
        self.result_filter.setPlaceholderText("筛选批次 / 后端 / 修订 / 备注")
        self.result_filter.textChanged.connect(self._apply_result_filter)
        filter_row.addWidget(self.result_filter, 1)
        self.starred_only = QtWidgets.QCheckBox("仅收藏")
        self.starred_only.toggled.connect(self._apply_result_filter)
        filter_row.addWidget(self.starred_only)
        layout.addLayout(filter_row)

        self.result_tree = QtWidgets.QTreeWidget()
        self.result_tree.setHeaderLabels(["批次 / 候选设计", "版本 · 后端 · 状态"])
        self.result_tree.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.result_tree.setUniformRowHeights(True)
        self.result_tree.header().setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        self.result_tree.header().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        self.result_tree.currentItemChanged.connect(self._on_result_tree_current_changed)
        self.result_tree.itemDoubleClicked.connect(lambda item, _col: self.open_result(item))
        self.result_tree.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.result_tree.customContextMenuRequested.connect(self._result_context_menu)
        thin_scrollbars(self.result_tree)
        layout.addWidget(self.result_tree, 1)

        row = QtWidgets.QHBoxLayout()
        row.setSpacing(SPACING["xs"])
        self.next_round_button = primary(button("下一轮 →", self.next_round, row))
        self.compare_batch_button = button("本批叠合", self.compare_batch, row)
        self.compare_batch_button.setToolTip("一键将所选批次的全部候选设计叠合到该批次对应的精确输入快照")
        self.star_button = button("★", self.toggle_star_selected, row)
        self.star_button.setToolTip("收藏或取消收藏当前候选设计")
        self.star_button.setProperty("role", "chip")
        self.trajectory_button = button("轨迹", self.open_trajectory, row)
        self.result_menu_button = menu_button("更多", row)
        menu = self.result_menu_button.menu()
        menu.addAction("与输入单独叠合", self.compare_result)
        menu.addAction("高亮 Motif 侧链（Sticks）", self.highlight_motif_sidechains)
        menu.addAction("同屏显示所选多个设计", self.show_selected_multi)
        menu.addSeparator()
        menu.addAction("导出当前带注释 CIF…", self.export_current)
        menu.addAction("导出所选批次 ZIP…", self.export_batch)
        menu.addAction("取消所选运行中批次", self.cancel_selected_batch)
        menu.addAction("强制从服务端重载当前结构", self.reload_view)
        layout.addLayout(row)

        self.report = QtWidgets.QPlainTextEdit()
        self.report.setReadOnly(True)
        self.report.setPlaceholderText("验证信息、生成警告及分析结果")
        self.report.setMinimumHeight(96)
        self.report_toggle = collapsible("详情 · 0", self.report, layout)

    # ------------------------------------------------------------------ Endpoint routing helpers

    def _api_for_endpoint(self, endpoint_url: Optional[str]) -> ApiClient:
        """Strictly resolve the ApiClient owning ``endpoint_url`` without falling back to another host."""
        norm = _norm_url(endpoint_url or "")
        if not norm:
            if self.api is None or getattr(self.api, "closed", False):
                raise ValueError("尚未连接到 RFD4 Studio。")
            return self.api
        ep_api = self.pool.get_api(norm)
        if ep_api is not None and not getattr(ep_api, "closed", False):
            return ep_api
        if (
            self.api is not None
            and not getattr(self.api, "closed", False)
            and _norm_url(self.api.base_url) == norm
        ):
            return self.api
        raise ValueError(f"节点 {norm} 当前离线或未连接，请先在「节点与连接」中重新连接。")

    def _endpoint_for_session(self, sid: str) -> str:
        rec = self.sessions.get(sid) or {}
        ep = _norm_url(rec.get("endpoint_url", ""))
        if ep:
            return ep
        return _norm_url(self.api.base_url) if self.api is not None else ""

    def _api_for_session(self, sid: str) -> ApiClient:
        return self._api_for_endpoint(self._endpoint_for_session(sid))

    def _env_token_url(self) -> str:
        """Return the normalized endpoint URL explicitly bound to RFD4_ACCESS_TOKEN via RFD4_STUDIO_URL."""
        return _norm_url(os.environ.get("RFD4_STUDIO_URL", ""))

    def _env_token_for(self, target_url: str) -> str:
        norm_target = _norm_url(target_url)
        bound = self._env_token_url()
        if norm_target and bound and norm_target == bound:
            return os.environ.get("RFD4_ACCESS_TOKEN", "")
        return ""

    def _resolve_memory_token(self, target_url: str) -> str:
        """Resolve an in-memory session token for ``target_url`` without touching disk credentials."""
        norm = _norm_url(target_url)
        if not norm:
            return ""
        tok = self._memory_tokens.get(norm, "")
        if tok:
            return tok
        for state in self.pool.states():
            if state.config.url == norm and state.config.token:
                return state.config.token
        if self._custom_token_loader is not None:
            try:
                return str(self._custom_token_loader(norm) or "")
            except Exception:
                return ""
        return ""

    def _collect_known_tokens(self) -> tuple[str, ...]:
        tokens: set[str] = set()
        if self.api is not None and self.api.token:
            tok = str(self.api.token).strip()
            if tok:
                tokens.add(tok)
        for tok in self._memory_tokens.values():
            clean = str(tok or "").strip()
            if clean:
                tokens.add(clean)
        for state in self.pool.states():
            clean = str(state.config.token or "").strip()
            if clean:
                tokens.add(clean)
        env_tok = str(os.environ.get("RFD4_ACCESS_TOKEN", "") or "").strip()
        if env_tok:
            tokens.add(env_tok)
        return tuple(sorted(tokens, key=len, reverse=True))

    def _purge_legacy_credentials(self, urls=()) -> list[str]:
        """Delete any legacy on-disk credential files and surface deletion failures."""
        norm_urls: list[str] = []
        seen: set[str] = set()
        for url in urls or ():
            norm = _norm_url(url)
            if not norm or norm in seen:
                continue
            seen.add(norm)
            norm_urls.append(norm)

        errors: list[str] = []
        if self._custom_token_saver is not None:
            for norm in norm_urls:
                try:
                    self._custom_token_saver(norm, "")
                except Exception as exc:
                    errors.append(f"{norm}: {exc}")
        else:
            errors.extend(purge_all_legacy_token_files(extra_urls=norm_urls))

        if errors:
            msg = redact_secrets(
                "旧凭据文件清理失败：" + "；".join(errors[:2]),
                extra_tokens=self._collect_known_tokens(),
            )
            self.last_error = msg
            if hasattr(self, "error_banner"):
                self.error_banner.show_message(msg)
            if hasattr(self, "report"):
                self._set_report("\n".join(errors), len(errors), error=True)
        return errors

    # ------------------------------------------------------------------ Feedback & async

    def _set_report(self, text, count=0, error=False):
        self.report.setPlainText(text)
        self.report_toggle.setText(("错误" if error else "详情") + " · %d" % count)
        self.report_toggle.setToolTip(text)
        if error:
            self.report_toggle.setChecked(True)
        self.tabs.setTabText(3, "4 结果" + (" · %d" % count if count else ""))

    def _issues_report(self, issues, success):
        errors = any(str(issue.get("severity", "")).lower() in ("error", "fatal") for issue in issues)
        self._set_report(
            "\n".join("[%s] %s" % (issue.get("severity", ""), issue.get("message", "")) for issue in issues)
            or success,
            len(issues),
            errors,
        )
        if errors and issues:
            first_msg = issues[0].get("message", "输入验证存在错误，请查看详情。")
            self.error_banner.show_message(f"输入验证提示：{first_msg}")
        else:
            self.error_banner.clear()
        return errors

    def _set_ready(self):
        connected = self.api is not None
        has_input = connected and self.current is not None
        primary_busy = self._busy or bool(self._applying_result)
        summary = self.job_manager.active_summary()
        active_shards = summary["active_shards"]

        self.object_combo.setEnabled(connected)
        self.connect_button.setEnabled(not ("connect" in self._busy_domains))
        self.connect_button.setText("节点与连接…" if connected else "连接 RFD4 Studio…")
        self.offline_hint.setVisible(not connected and not primary_busy)
        self.offline_space.setVisible(not connected)
        self.active_row.setVisible(connected)
        self.tabs.setVisible(connected)
        self.task_toggle.setVisible(connected or active_shards > 0)
        self.task_details.setVisible((connected or active_shards > 0) and self.task_toggle.isChecked())

        self.tabs.setEnabled(connected)
        self.tools_button.setEnabled(has_input or self._active_local_key is not None)
        self.preview_button.setEnabled(has_input)
        if not has_input and self.preview_button.isChecked():
            self.preview_button.setChecked(False)
        self.readonly_notice.setVisible(bool(connected and self._active_local_key and self.current))
        self.generate_button.setEnabled(has_input and not ("submit" in self._busy_domains))
        self.edit_page.setEnabled(self._active_local_key is None)
        self.apply_button.setEnabled(has_input and "edit" not in self._busy_domains)
        self.contig_board.setEnabled("edit" not in self._busy_domains)
        self.recover_button.setEnabled(connected)

        total_targets = len(self.pool.all_targets())
        total_batches = len(self.job_manager.batches)
        if active_shards > 0:
            done_n = summary["completed_samples"]
            total_n = max(1, summary["total_samples"])
            elapsed = _fmt_elapsed(summary["elapsed_seconds"])
            self.task_toggle.setText(f"任务找回 · {active_shards} 活跃")
            self.queue_summary.setText(f"后端 {total_targets} · 批次 {total_batches} · 活跃分片 {active_shards}")
            self.feedback_bar.set_determinate_progress(
                done_n,
                total_n,
                text=f"并行生成中：{done_n}/{total_n}（{active_shards} 个活跃分片 · {elapsed}）",
                show_cancel=True,
            )
        else:
            self.task_toggle.setText("任务找回")
            if connected:
                self.queue_summary.setText(f"可用后端 {total_targets} 个 · 历史批次 {total_batches} 个")
            else:
                self.queue_summary.setText("未连接")
            if not (self._busy_domains - _BACKGROUND_DOMAINS):
                self.feedback_bar.set_busy(False)

        if has_input and self.isVisible():
            if not self.selection_timer.isActive():
                self.selection_timer.start()
        else:
            self.selection_timer.stop()

        self._sync_apply_button()
        self._update_layer_action_buttons()

    def _error(self, error):
        """Show non-modal inline error WITHOUT stealing focus or duplicating text."""
        self.last_error = error
        msg = redact_secrets(str(error), extra_tokens=self._collect_known_tokens())
        self.error_banner.show_message(msg)
        self._set_report(msg, 1, error=True)

    def request(
        self,
        call,
        done,
        message="",
        failed=None,
        background=False,
        domain="primary",
        latest_wins=False,
        on_discard=None,
    ):
        """Non-blocking, domain-scoped async HTTP runner with connection generation guard."""
        if self._closed:
            if on_discard is not None:
                on_discard()
            return False
        if background:
            if self._polling:
                if on_discard is not None:
                    on_discard()
                return False
            self._polling = True
        else:
            if not latest_wins and domain in self._busy_domains:
                if on_discard is not None:
                    on_discard()
                return False
            self._busy_domains.add(domain)

        self._request_id += 1
        key = self._request_id
        seq = self._domain_seq.get(domain, 0) + 1
        self._domain_seq[domain] = seq
        conn_gen = self._connection_gen
        self._callbacks[key] = (
            done,
            failed,
            background,
            domain,
            seq,
            latest_wins,
            conn_gen,
            on_discard,
        )

        if message and not background and domain not in _BACKGROUND_DOMAINS:
            self.feedback_bar.set_busy(True, text=message, indeterminate=True)
        self._set_ready()

        def execute():
            try:
                result, error = call(), None
            except Exception as caught:
                result, error = None, caught
            if self._closed:
                return
            try:
                self.finished.emit(key, result, error)
            except RuntimeError:
                pass

        threading.Thread(target=execute, daemon=True, name=f"rfd4-{domain}").start()
        return True

    def _finish_request(self, key, result, error):
        entry = self._callbacks.pop(key, None)
        if entry is None:
            return
        done, failed, background, domain, seq, latest_wins, conn_gen, on_discard = entry
        if self._closed:
            if on_discard is not None:
                try:
                    on_discard()
                except Exception:
                    pass
            return

        gen_stale = (domain != "connect") and (conn_gen != self._connection_gen)
        seq_stale = latest_wins and self._domain_seq.get(domain) != seq
        stale = gen_stale or seq_stale

        self._applying_result += 1
        if background:
            self._polling = False
        elif not seq_stale:
            self._busy_domains.discard(domain)
        try:
            if stale:
                if on_discard is not None:
                    on_discard()
                return
            if error is not None:
                if on_discard is not None:
                    on_discard()
                (failed or self._error)(error)
            else:
                # Never let unrelated background ticks wipe an active user-facing error banner!
                if not background and domain not in _BACKGROUND_DOMAINS:
                    self.error_banner.clear()
                done(result)
        except Exception as caught:
            self._error(caught)
        finally:
            self._applying_result -= 1
            if not (self._busy_domains - _BACKGROUND_DOMAINS) and not self.job_active:
                self.feedback_bar.set_busy(False)
            self._set_ready()

    # ------------------------------------------------------------------ Connection & Multi-Endpoint Pool

    def _remember_backend(self):
        if self.api:
            raw_backend = self.backend.currentData()
            if raw_backend is None:
                return
            known = self._collect_known_tokens()
            raw_str = str(raw_backend)
            safe_backend = redact_secrets(raw_str, extra_tokens=known)
            if safe_backend != raw_str or "[REDACTED]" in safe_backend:
                return
            self.settings.setValue("backend:" + self.api.base_url, safe_backend)

    def _connection_failed(self, error):
        safe_err = redact_secrets(str(error), extra_tokens=self._collect_known_tokens())
        self.last_error = safe_err
        self.connection_label.setText("● 未连接")
        self.connection_label.setToolTip(safe_err)
        self.status.setText("连接失败 · 打开节点与连接重试")
        self.status.setToolTip(safe_err)

    def _restore_connection(self):
        url = _norm_url(str(self.settings.value("url", "")))
        if not url or self.api or "connect" in self._busy_domains or not self.settings.value("auto_connect", True, type=bool):
            return
        self._purge_legacy_credentials([url])
        try:
            token = self._env_token_for(url) or self._resolve_memory_token(url)
            self.connect_to(url, token, automatic=True)
        except Exception as error:
            self._connection_failed(error)

    def connection_dialog(self):
        saved_url = _norm_url(str(self.settings.value("url", "")))
        primary_url = (
            self.api.base_url
            if self.api
            else (saved_url or "http://127.0.0.1:17862")
        )
        env_url = self._env_token_url()
        primary_token = (
            self.api.token
            if self.api
            else (self._env_token_for(primary_url) or self._resolve_memory_token(primary_url))
        )
        remember = self.settings.value("auto_connect", True, type=bool)
        dialog = ConnectionPoolDialog(
            self,
            primary_url=primary_url,
            primary_token=primary_token,
            remember=remember,
            pool=self.pool,
            env_token_url=env_url,
            token_loader=self._resolve_memory_token,
        )
        if dialog.exec_() == QtWidgets.QDialog.Accepted:
            cfg = dialog.result_config()
            self.connect_to(
                cfg["primary_url"],
                cfg["primary_token"],
                remember=cfg["remember"],
                extra_nodes=cfg["extra_nodes"],
                replace_extras=True,
            )

    def _update_connection_header(self):
        if self.api is None:
            self.connection_label.setText("● 未连接")
            return
        mode = "回放 · 不运行模型" if self.capabilities.get("mode") == "replay" else "已连接"
        all_targets = self.pool.all_targets()
        connected_nodes = sum(1 for s in self.pool.states() if s.connected)
        self.connection_label.setText(
            f"● {mode} · {connected_nodes} 节点 / {len(all_targets)} 后端"
            if connected_nodes > 1
            else f"● {mode} · {len(all_targets)} 后端"
        )

    def connect_to(
        self,
        url,
        token="",
        remember=None,
        automatic=False,
        *,
        extra_nodes: Optional[list[dict]] = None,
        replace_extras: bool = False,
    ):
        try:
            api = ApiClient(url, token)
        except Exception as error:
            self._error(error)
            return

        # Build the exact extra-node spec list atomically (tokens stay in memory only — NEVER written to disk!)
        resolved_extras: list[dict] = []
        prior_pool_urls = [st.config.url for st in self.pool.states()]
        if self.api is not None:
            prior_pool_urls.append(_norm_url(self.api.base_url))

        if replace_extras:
            for entry in (extra_nodes or []):
                ep_url = _norm_url(entry.get("url", ""))
                if not ep_url or ep_url == api.base_url:
                    continue
                ep_tok = str(entry.get("token", "") or "")
                resolved_extras.append(
                    {
                        "url": ep_url,
                        "token": ep_tok,
                        "label": str(entry.get("label", "") or ""),
                        "enabled": bool(entry.get("enabled", True)),
                    }
                )
        else:
            old_primary = _norm_url(self.api.base_url) if self.api is not None else ""
            seen_urls: set[str] = {api.base_url}
            for state in self.pool.states():
                ep_url = state.config.url
                if ep_url in seen_urls or (old_primary and ep_url == old_primary and ep_url != api.base_url):
                    continue
                seen_urls.add(ep_url)
                resolved_extras.append(
                    {
                        "url": ep_url,
                        "token": state.config.token,
                        "label": state.config.label,
                        "enabled": state.config.enabled,
                    }
                )
            for cfg in load_endpoint_pool(base_dir=self._cache_root):
                ep_url = _norm_url(cfg.get("url", ""))
                if not ep_url or ep_url in seen_urls or (old_primary and ep_url == old_primary):
                    continue
                seen_urls.add(ep_url)
                ep_tok = self._resolve_memory_token(ep_url)
                resolved_extras.append(
                    {
                        "url": ep_url,
                        "token": ep_tok,
                        "label": str(cfg.get("label", "") or ""),
                        "enabled": bool(cfg.get("enabled", True)),
                    }
                )

        # Probe ONLY the primary endpoint once so Host startup is fast and never blocked by slow secondary nodes!
        def connect_primary():
            return api.capabilities()

        def connected(caps):
            new_norm = _norm_url(api.base_url)
            changed = (
                (self.api is not None and _norm_url(self.api.base_url) != new_norm)
                or (bool(self._workspace_endpoint_url) and self._workspace_endpoint_url != new_norm)
            )
            if changed or replace_extras:
                self._connection_gen += 1
            if changed:
                self.timer.stop()
                self.preview.clear(restore_default_style=True)
                with QtCore.QSignalBlocker(self.preview_button):
                    self.preview_button.setChecked(False)
                self.preview_pane.hide()
                self.preview_button.setText("条件图层")
                self.preview.enabled = False
                self._cleanup_bridge_objects()
                self.current = None
                self._reset_contig()
                self._active_local_key = None
                self._last_loaded_candidate_key = None
                self._chips_initialized = False
                self.sessions.clear()
                self._batch_ref_cifs.clear()
                self.object_combo.clear()
                self.result_tree.clear()
                self.batches.clear()
                self.job_manager = JobManager()
                self.timeline = RevisionTimeline()
                self.bridge = DisplayBridge()
                self.preview = ConditionPreview(self.bridge)

            # Atomically replace EndpointPool with ONLY new primary + explicitly configured extras
            old_pool = self.pool
            old_api = self.api
            new_pool = EndpointPool()
            new_pool.add_or_update(api.base_url, token=api.token, label="主节点", enabled=True)
            new_pool.set_primary(api.base_url)
            new_pool.register_connected(api.base_url, api, caps)
            active_urls = {api.base_url}
            for entry in resolved_extras:
                active_urls.add(entry["url"])
                new_pool.add_or_update(
                    entry["url"],
                    token=entry["token"],
                    label=entry["label"],
                    enabled=entry["enabled"],
                )
            self.pool = new_pool
            self.api = api

            # Keep tokens strictly in memory (NEVER write tokens to disk!)
            if api.token:
                self._memory_tokens[api.base_url] = api.token
            else:
                self._memory_tokens.pop(api.base_url, None)
            for entry in resolved_extras:
                if entry["token"]:
                    self._memory_tokens[entry["url"]] = entry["token"]
            if replace_extras:
                for stale_url in list(self._memory_tokens):
                    if stale_url not in active_urls:
                        self._memory_tokens.pop(stale_url, None)

            if old_pool is not None:
                try:
                    old_pool.close_all()
                except Exception:
                    pass
            if old_api is not None and old_api is not api:
                try:
                    old_api.close()
                except Exception:
                    pass

            self.capabilities = caps
            self.settings.setValue("url", api.base_url)
            if remember is not None:
                # Decouple auto_connect from token persistence
                self.settings.setValue("auto_connect", bool(remember))
            # Always purge any legacy disk credentials on connect (automatic or manual) — zero token disk persistence!
            self._purge_legacy_credentials(
                [api.base_url, *[e["url"] for e in resolved_extras], *prior_pool_urls]
            )
            save_endpoint_pool(
                self.pool.serialize_configs(),
                base_dir=self._cache_root,
                extra_tokens=self._collect_known_tokens(),
            )

            self.job_id.setText(str(self.settings.value("job:" + api.base_url, "")))
            title = str(caps.get("title", "RFD4")).splitlines()[0]
            mode = "回放 · 不运行模型" if caps.get("mode") == "replay" else "已连接"
            self._update_connection_header()
            self.connection_label.setToolTip("%s\n%s\n%s" % (title, mode, api.base_url))

            self.example_combo.clear()
            for example in caps.get("examples", []):
                self.example_combo.addItem(example.get("label", example["id"]), example["id"])

            self.backend.clear()
            for value in caps.get("backend_ids", ["default"]):
                self.backend.addItem(value, value)
            preferred = self.settings.value("backend:" + api.base_url, caps.get("default_backend", "default"))
            self.backend.setCurrentIndex(max(0, self.backend.findData(preferred)))

            self._refresh_backend_chips()

            defaults = caps.get("k_defaults", [16.0, 4.0])
            self.backbone_k.setValue(defaults[0])
            self.latent_k.setValue(defaults[1])
            self.conditions.configure(caps.get("conditions", {}))
            self.operations.configure(caps)
            self.refresh_objects()

            # Hydrate local persistent cache (batches, timeline, starred candidates)
            self._workspace_endpoint_url = _norm_url(api.base_url)
            self.cache_store = WorkspaceCacheStore(
                api.base_url,
                base_dir=self._cache_root,
                token_provider=self._collect_known_tokens,
            )
            self._load_persisted_workspace()
            if self.job_active and not self.timer.isActive():
                self.timer.start()

            self.last_error = None
            all_targets = self.pool.all_targets()
            self.feedback_bar.show_transient(f"已连接 · {len(all_targets)} 个可用计算后端")
            self._on_generation_params_changed()

            # Probe enabled secondary nodes asynchronously WITHOUT blocking primary readiness!
            secondary_urls = [
                entry["url"] for entry in resolved_extras if entry.get("enabled", True)
            ]
            if secondary_urls:
                self._probe_secondary_endpoints(new_pool, secondary_urls)

        def connect_failed(err):
            try:
                api.close()
            except Exception:
                pass
            # Also purge legacy disk credentials on authentication / connection failures
            self._purge_legacy_credentials(
                [api.base_url, *[e["url"] for e in resolved_extras], *prior_pool_urls]
            )
            if automatic:
                self._connection_failed(err)
            else:
                self._error(err)

        self.connection_label.setText("● 连接中")
        self.request(
            connect_primary,
            connected,
            "正在连接主 RFD4 Studio 服务…",
            failed=connect_failed,
            domain="connect",
            latest_wins=True,
        )

    def _probe_secondary_endpoints(self, pool_owner: EndpointPool, urls: list[str]):
        def probe():
            results = {}
            if not urls:
                return results
            with ThreadPoolExecutor(max_workers=min(4, len(urls))) as ex:
                futs = {u: ex.submit(pool_owner.connect_endpoint, u, 15.0) for u in urls}
                for u, fut in futs.items():
                    results[u] = fut.result()
            return results

        def done(_results):
            if pool_owner is not self.pool:
                return
            self._refresh_backend_chips()
            self._update_connection_header()
            self._on_generation_params_changed()

        self.request(probe, done, failed=lambda _e: None, domain="pool_sync", latest_wins=True)

    def _refresh_backend_chips(self):
        targets = self.pool.all_targets()
        prev_selected = set(self.backend_chips.selected_ids())
        items = []
        for ep_url, backend_id, display in targets:
            tid = f"{ep_url}||{backend_id}"
            items.append((tid, display, f"节点 {ep_url} · 后端 {backend_id}"))
        self.backend_chips.set_items(items)
        if items:
            if self.auto_all_backends.isChecked() or not self._chips_initialized:
                self.backend_chips.set_selected_ids([tid for tid, _, _ in items])
                self._chips_initialized = True
            else:
                # Preserve explicit empty manual selection — never snap back to all!
                valid = [tid for tid, _, _ in items if tid in prev_selected]
                self.backend_chips.set_selected_ids(valid)

        # Keep inline recover_endpoint selector synced (replaces modal QInputDialog)
        prev_ep = self.recover_endpoint.currentData()
        connected_eps = [
            (st.config.label or st.config.url, st.config.url)
            for st in self.pool.states()
            if st.connected and st.config.enabled and st.api is not None and not getattr(st.api, "closed", False)
        ]
        with QtCore.QSignalBlocker(self.recover_endpoint):
            self.recover_endpoint.clear()
            for lbl, url in connected_eps:
                self.recover_endpoint.addItem(str(lbl), url)
            idx = self.recover_endpoint.findData(prev_ep)
            if idx >= 0:
                self.recover_endpoint.setCurrentIndex(idx)
        self.recover_endpoint.setVisible(len(connected_eps) > 1)

    def _selected_generation_targets(self) -> list[tuple[str, str]]:
        all_targets = [(ep, bk) for ep, bk, _ in self.pool.all_targets()]
        if self.auto_all_backends.isChecked():
            return all_targets
        # Manual mode: respect exact user selection — NEVER silently fall back to primary when user unchecked all!
        selected_ids = self.backend_chips.selected_ids()
        chosen = []
        for tid in selected_ids:
            if "||" in tid:
                ep, bk = tid.split("||", 1)
                chosen.append((ep, bk))
        return chosen

    def _on_backend_chips_changed(self, _ids):
        if self.auto_all_backends.isChecked():
            all_ids = [f"{ep}||{bk}" for ep, bk, _ in self.pool.all_targets()]
            if set(_ids) != set(all_ids):
                with QtCore.QSignalBlocker(self.auto_all_backends):
                    self.auto_all_backends.setChecked(False)
        self._on_generation_params_changed()

    def _load_persisted_workspace(self):
        if self.cache_store is None:
            return
        manifest = self.cache_store.load_manifest()
        rev_data = manifest.get("revisions")
        if isinstance(rev_data, dict):
            self.timeline = RevisionTimeline.from_dict(rev_data)
        batches_meta = manifest.get("batches") or []
        if batches_meta and not self.job_manager.batches:
            self.job_manager.load_batches(batches_meta)
            # Rehydrate cached CIFs preserving EXACT original candidate indices (never compact!)
            for batch in self.job_manager.batches.values():
                ref_cif = self.cache_store.load_reference_cif(batch.batch_id)
                if ref_cif:
                    self._batch_ref_cifs[batch.batch_id] = ref_cif
                for shard in batch.shards:
                    expected = max(int(shard.expected_designs), int(shard.sample_count))
                    restored: list[Optional[str]] = [
                        self.cache_store.load_candidate_cif(shard.job_id, idx)
                        for idx in range(expected)
                    ]
                    if any(c is not None for c in restored):
                        shard.expected_designs = expected
                        shard.designs = restored
                        self.batches[shard.job_id] = restored
            self._rebuild_result_tree()
        if self.job_active and not self.timer.isActive():
            self.timer.start()

    def _save_persisted_workspace(
        self,
        *,
        job_manager: Optional[JobManager] = None,
        cache_store: Optional[WorkspaceCacheStore] = None,
        timeline: Optional[RevisionTimeline] = None,
        strict: bool = False,
    ):
        cs = cache_store if cache_store is not None else self.cache_store
        jm = job_manager if job_manager is not None else self.job_manager
        tl = timeline if timeline is not None else self.timeline
        if cs is None:
            if strict:
                raise RuntimeError("本地工作区缓存未初始化，无法保存批次清单。")
            return
        try:
            cs.save_manifest(
                jm.export_batches(include_cifs=False),
                tl,
                extra_tokens=self._collect_known_tokens(),
            )
        except Exception:
            if strict:
                raise

    # ------------------------------------------------------------------ Input & Fast Local Preview

    def parse_options(self):
        return {
            "preset": self.parse_preset.currentData() or "minimal",
            "assembly": self.assembly.text().strip() or "1",
            "model": None if self.model.value() < 0 else self.model.value(),
            "remove_waters": self.remove_waters.isChecked(),
            "hydrogen_policy": self.hydrogen.currentData(),
        }

    def _create_and_view(self, payload, label=None, ready=None, local_preview_key=None):
        if not self.api:
            return
        api = self.api
        ep_url = _norm_url(api.base_url)
        previous_display = self._active_local_key or self.current

        def cleanup_preview():
            if local_preview_key:
                self.bridge.drop_object(local_preview_key)
                if previous_display and previous_display in self.bridge.objects:
                    try:
                        self.bridge.activate(previous_display)
                    except Exception:
                        pass

        def create():
            result = api.create_session(**payload)
            return api.view(result["session_id"])

        def opened(view):
            if local_preview_key:
                self.bridge.drop_object(local_preview_key)
            self._activate_view(view, label, operation="open", endpoint_url=ep_url)
            self.partial.setChecked(False)
            if ready:
                ready(view)
            self.feedback_bar.show_transient("输入已就绪，可在 PyMOL 中选择残基并使用一键快捷条件。")

        self.request(
            create,
            opened,
            "正在同步结构到服务端…",
            domain="primary",
            latest_wins=True,
            on_discard=cleanup_preview,
        )

    def import_file(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "导入结构", "", "结构 (*.cif *.mmcif)")
        if not path:
            return
        try:
            file = Path(path)
            if file.stat().st_size > 32 * 1024 * 1024:
                raise ValueError("输入超过 32 MiB。")
            cif_text = file.read_text(encoding="utf-8")
            preview_key = "local_import:" + uuid.uuid4().hex[:8]
            self.bridge.load_local_cif(preview_key, cif_text, label=file.stem, group="rfd4_inputs")
            self.bridge.activate(preview_key)
            self.feedback_bar.show_transient(f"已本地预览 {file.name}，后台同步中…")
            self._create_and_view(
                {"cif": cif_text, "name": file.name, "parse_options": self.parse_options()},
                label=file.name,
                local_preview_key=preview_key,
            )
        except Exception as error:
            self._error(error)

    def import_example(self):
        example = self.example_combo.currentData()
        if example:
            self._create_and_view({"example_id": example}, self.example_combo.currentText())

    def refresh_objects(self):
        current = self.native_object.currentText()
        self.native_object.clear()
        self.native_object.addItems(
            [name for name in cmd.get_object_list("all") if not name.startswith(MARKER_PREFIX)]
        )
        if current:
            self.native_object.setCurrentText(current)

    def import_object(self):
        obj = self.native_object.currentText()
        if obj.startswith(MARKER_PREFIX) or obj not in cmd.get_object_list("all"):
            self._error(ValueError("请刷新并选择一个分子对象。"))
            return
        try:
            cif = cmd.get_str("cif", "model " + obj, state=1)
            self._create_and_view(
                {"cif": cif, "name": obj + ".cif", "parse_options": self.parse_options()},
                label=obj,
            )
        except Exception as error:
            self._error(error)

    # ------------------------------------------------------------------ Active View & Editable Layers

    def _activate_view(
        self,
        view,
        label=None,
        *,
        from_cache: bool = False,
        force_reload: bool = False,
        operation: Optional[str] = None,
        payload: Optional[dict] = None,
        endpoint_url: Optional[str] = None,
        make_current: bool = True,
    ):
        sid = view["session_id"]
        previous = self.sessions.get(sid, {})
        before_view = previous.get("view")
        old_label = previous.get("label")
        resolved_label = label or old_label or view.get("name", sid[:8])
        resolved_ep = _norm_url(
            endpoint_url
            or previous.get("endpoint_url")
            or (self.api.base_url if self.api is not None else "")
        )

        # Load/update PyMOL object (zero-rebuild fast path when geometry & placeholders unchanged)
        self.bridge.load(
            view,
            label=resolved_label,
            force_reload=force_reload,
            group="rfd4_inputs",
        )

        self.sessions[sid] = {
            "view": view,
            "label": resolved_label,
            "endpoint_url": resolved_ep,
        }
        if "lineage" in previous:
            self.sessions[sid]["lineage"] = previous["lineage"]

        # Record in RevisionTimeline and local persistence
        if operation is not None or before_view is None or before_view.get("revision") != view.get("revision"):
            delta_msg = (
                describe_edit_delta(operation or "open", payload or {}, before_view, view)
                if operation
                else None
            )
            self.timeline.record(
                sid,
                view,
                operation=operation or "open",
                payload=payload,
                label=resolved_label,
                lineage=self.sessions[sid].get("lineage"),
            )
            if self.cache_store is not None:
                self.cache_store.record_recent_session(
                    sid,
                    resolved_label,
                    view["revision"],
                    extra_tokens=self._collect_known_tokens(),
                )
            self._save_persisted_workspace()
        else:
            delta_msg = None

        if not make_current:
            self._refresh_object_combo()
            return delta_msg

        self._active_local_key = None
        self.current = sid
        self.bridge.activate(sid)
        self._refresh_object_combo()

        structure = view["structure"]
        self.conditions.set_structure(structure)
        self.operations.set_structure(structure)
        self.operations.set_sessions(
            [(key, record["label"]) for key, record in self.sessions.items() if key != sid]
        )

        summary = "%s · %s 原子 · 修订 %s\n节点：%s\n链：%s" % (
            resolved_label,
            structure.get("atom_count", len(view["atom_ids"])),
            view["revision"],
            resolved_ep or "-",
            " / ".join(structure.get("chain_ids", [])),
        )
        short_summary = "%s 原子 · %s 链 · r%s" % (
            structure.get("atom_count", len(view["atom_ids"])),
            len(structure.get("chain_ids", [])),
            view["revision"],
        )
        for lbl in (self.input_summary, self.generate_summary):
            lbl.setText(short_summary)
            lbl.setToolTip(summary)

        self._set_preview_view(view, preserve_focus=not from_cache)
        self._refresh_contig(view)
        self._on_generation_params_changed()

        issues = structure.get("validation", [])
        self._issues_report(issues, "输入交互验证通过。")

        if self._revision_dialog is not None and self._revision_dialog.isVisible():
            self._revision_dialog.refresh(sid, resolved_label)

        self._set_ready()
        return delta_msg

    def _refresh_object_combo(self):
        self.object_combo.blockSignals(True)
        self.object_combo.clear()
        for key, record in self.sessions.items():
            rev = record["view"].get("revision", 0)
            self.object_combo.addItem(f"{record['label']} (r{rev})", key)
        if self.current:
            self.object_combo.setCurrentIndex(self.object_combo.findData(self.current))
        self.object_combo.blockSignals(False)

    def _set_preview_view(self, view, preserve_focus: bool = True):
        specs = self.capabilities.get("conditions", {})
        self.preview_layers = layers_for_view(view, specs)
        selected = self._selected_layers_from_tree() if preserve_focus else ()
        previous_focus = selected[0].layer_id if len(selected) == 1 else None
        previous_group = (selected[0].key, selected[0].label) if len(selected) > 1 else None

        tree = self.annotation_tree
        expanded_keys = set()
        for i in range(tree.topLevelItemCount()):
            top = tree.topLevelItem(i)
            if top.isExpanded():
                expanded_keys.add(top.text(0))

        restored_item = None
        with QtCore.QSignalBlocker(tree):
            tree.clear()
            groups = {}
            for layer in self.preview_layers:
                groups.setdefault((layer.key, layer.label), []).append(layer)
            for (key, label), layers in groups.items():
                restore_group = (key, label) == previous_group
                if key in specs and key != "chain_centroid":
                    label = _label(key, specs[key])
                hidden_all = all(self.preview.is_layer_hidden(lyr.layer_id) for lyr in layers)
                display_label = f"[隐藏] {label}" if hidden_all else label
                parent = QtWidgets.QTreeWidgetItem(
                    [display_label, layers[0].value if len(layers) == 1 else f"{len(layers)} 项"]
                )
                parent.setData(0, QtCore.Qt.UserRole, sorted({idx for lyr in layers for idx in lyr.indices}))
                parent.setData(0, QtCore.Qt.UserRole + 1, tuple(layers))
                tree.addTopLevelItem(parent)
                if restore_group:
                    restored_item = parent
                if len(layers) > 1:
                    for layer in layers:
                        detail, sep, amount = layer.value.rpartition(" · ")
                        base_text = detail if sep else layer.value
                        if self.preview.is_layer_hidden(layer.layer_id):
                            base_text = f"[隐藏] {base_text}"
                        child = QtWidgets.QTreeWidgetItem([base_text, amount if sep else ""])
                        child.setData(0, QtCore.Qt.UserRole, list(layer.indices))
                        child.setData(0, QtCore.Qt.UserRole + 1, (layer,))
                        self._set_layer_color(child, layer.color)
                        parent.addChild(child)
                        if previous_focus and layer.layer_id == previous_focus:
                            restored_item = child
                    if display_label in expanded_keys or label in expanded_keys:
                        parent.setExpanded(True)
                elif layers:
                    self._set_layer_color(parent, layers[0].color)
                    if previous_focus and layers[0].layer_id == previous_focus:
                        restored_item = parent
            if restored_item is not None:
                if restored_item.parent() is not None:
                    restored_item.parent().setExpanded(True)
                tree.setCurrentItem(restored_item)
            else:
                tree.setCurrentItem(None)

        self._update_preview_config()
        self.preview_status.setToolTip(
            "直接叠加在当前工作对象上，可随时编辑或删除条件而不退出图层视图。"
        )
        if self.preview_button.isChecked():
            self._preview_layer_changed(restored_item)

    @staticmethod
    def _set_layer_color(item, color):
        icon = QtGui.QPixmap(10, 10)
        icon.fill(QtGui.QColor.fromRgbF(*color))
        item.setIcon(0, QtGui.QIcon(icon))

    def _update_preview_config(self, *_):
        if not self.current or self.current not in self.sessions:
            return
        revision = self.sessions[self.current]["view"]["revision"]
        self.preview_status.setText(f"r{revision} · {len(self.preview_layers)} 个条件图层")

    def _toggle_condition_preview(self, enabled):
        self._preview_user_closed = not enabled
        self._set_condition_preview(enabled)

    def _set_condition_preview(self, enabled):
        self.preview_pane.setVisible(enabled)
        self.preview_button.setText("隐藏图层" if enabled else "条件图层")
        self.preview.enabled = bool(enabled)
        if enabled:
            if self._active_local_key and self.current:
                self._active_local_key = None
                self.bridge.activate(self.current)
                self._set_ready()
            item = self.annotation_tree.currentItem()
            self._preview_layer_changed(item)
        else:
            self.preview.clear(restore_default_style=True)

    def _return_to_active_input(self):
        if not self.current or self.current not in self.sessions:
            return
        self._active_local_key = None
        if self.current in self.bridge.objects:
            try:
                self.bridge.activate(self.current)
            except Exception:
                pass
        self._set_ready()
        self.feedback_bar.show_transient(f"已返回输入结构：{self.sessions[self.current]['label']}")

    def workspace_visibility_changed(self, visible):
        if not visible:
            self.selection_timer.stop()
        elif self.current is not None:
            self.selection_timer.start()

    def _show_all_preview_layers(self):
        with QtCore.QSignalBlocker(self.annotation_tree):
            self.annotation_tree.setCurrentItem(None)
        self._preview_layer_changed(None)

    def _selected_layers_from_tree(self) -> tuple[Layer, ...]:
        item = self.annotation_tree.currentItem()
        if item is None:
            return ()
        layers = item.data(0, QtCore.Qt.UserRole + 1)
        return tuple(layers) if layers else ()

    def _update_layer_action_buttons(self):
        layers = self._selected_layers_from_tree()
        has_layer = bool(layers)
        editable = any(getattr(lyr, "editable", False) for lyr in layers)
        self.layer_edit_btn.setEnabled(has_layer and editable)
        self.layer_toggle_btn.setEnabled(has_layer)
        self.layer_delete_btn.setEnabled(has_layer and editable)

    def _preview_layer_changed(self, item, _previous=None):
        layers = item.data(0, QtCore.Qt.UserRole + 1) if item is not None else None
        self.show_all_layers.setEnabled(layers is not None)
        self._update_layer_action_buttons()
        if layers:
            first = layers[0]
            if getattr(first, "editable", False) and first.key not in ("segment", "restraints"):
                if self.sender() is self.annotation_tree:
                    self._open_advanced_edit()
                    self.edit_mode.setCurrentIndex(0)
                self.conditions.focus_condition(
                    first.key,
                    raw_value=getattr(first, "raw_value", None),
                    chain=getattr(first, "chain", ""),
                )
        if not self.preview_button.isChecked() or not self.current or self.current not in self.sessions:
            return
        try:
            self.preview.draw(
                self.current,
                self.sessions[self.current]["view"],
                layers,
                self.preview_layers,
            )
        except Exception as error:
            self._error(error)

    def _edit_selected_layer(self):
        layers = self._selected_layers_from_tree()
        if not layers or not self.current:
            return
        first = layers[0]
        self._open_advanced_edit()
        if first.indices:
            self.selection.setText(self.bridge.select_indices(self.current, list(first.indices), allow_rigid_move=True))
            self._refresh_live_selection(force=True)
        if first.key == "restraints":
            self.edit_mode.setCurrentIndex(1)
            idx = self.operations.operation_combo.findData("distance-restraints")
            if idx >= 0:
                self.operations.operation_combo.setCurrentIndex(idx)
        elif first.key == "segment":
            self.edit_mode.setCurrentIndex(1)
            idx = self.operations.operation_combo.findData("segments")
            if idx >= 0:
                self.operations.operation_combo.setCurrentIndex(idx)
        else:
            self.edit_mode.setCurrentIndex(0)
            self.conditions.focus_condition(
                first.key,
                raw_value=getattr(first, "raw_value", None),
                chain=getattr(first, "chain", ""),
            )
        self.tabs.setCurrentIndex(1)
        area = self.tabs.widget(1)
        QtCore.QTimer.singleShot(0, lambda: area.ensureWidgetVisible(self.edit_mode))

    def _should_hide_layers(self, layers):
        return all(not self.preview.is_layer_hidden(layer.layer_id) for layer in layers)

    def _toggle_selected_layer_visibility(self):
        layers = self._selected_layers_from_tree()
        if layers:
            self._set_layers_hidden(layers, self._should_hide_layers(layers))

    def _set_layers_hidden(self, layers, hidden):
        if not self.current or self.current not in self.sessions:
            return
        for layer in layers:
            self.preview.set_layer_hidden(layer.layer_id, hidden)
        self._set_preview_view(self.sessions[self.current]["view"], preserve_focus=True)

    def _delete_selected_layer(self):
        layers = self._selected_layers_from_tree()
        if not layers or not self.current or self.current not in self.sessions:
            return
        first = layers[0]
        if not getattr(first, "editable", False):
            self.feedback_bar.show_transient("该图层类型不支持直接删除，请在结构操作页修改。")
            return
        view = self.sessions[self.current]["view"]
        indices = sorted({idx for lyr in layers for idx in lyr.indices})
        try:
            operation, payload = self.conditions.build_remove_action(
                first.key,
                indices,
                self.scope.currentData() or "atom",
                view["revision"],
                chain=getattr(first, "chain", ""),
                pair=getattr(first, "pair", None) or None,
            )
            self.edit_operation(operation, payload)
        except Exception as error:
            self._error(error)

    def _layer_context_menu(self, pos):
        item = self.annotation_tree.itemAt(pos)
        if item is None:
            return
        self.annotation_tree.setCurrentItem(item)
        layers = self._selected_layers_from_tree()
        if not layers:
            return
        menu = QtWidgets.QMenu(self.annotation_tree)
        if any(getattr(lyr, "editable", False) for lyr in layers):
            menu.addAction("跳转到编辑表单", self._edit_selected_layer)
        menu.addAction("载入到 PyMOL 选择", lambda: self.select_annotation(item))
        hidden = self._should_hide_layers(layers)
        menu.addAction("隐藏此图层" if hidden else "显示此图层", lambda: self._set_layers_hidden(layers, hidden))
        if any(getattr(lyr, "editable", False) for lyr in layers):
            menu.addSeparator()
            menu.addAction("删除此条件", self._delete_selected_layer)
        menu.exec_(self.annotation_tree.viewport().mapToGlobal(pos))

    # ------------------------------------------------------------------ Session Switching & History

    def _choose_session(self, index):
        sid = self.object_combo.itemData(index)
        if sid and (sid != self.current or self._active_local_key is not None):
            self.open_session(sid)

    def open_session(self, sid, force_network: bool = False):
        # Fast zero-HTTP switch when session is already cached locally and present in PyMOL!
        if (
            not force_network
            and sid in self.sessions
            and sid in self.bridge.objects
            and self.bridge.objects[sid] in cmd.get_names("objects")
        ):
            self._activate_view(self.sessions[sid]["view"], from_cache=True)
            self.feedback_bar.show_transient(f"已切换至 {self.sessions[sid]['label']}（本地秒切）")
            return
        try:
            api = self._api_for_session(sid)
        except Exception as error:
            self._error(error)
            return
        ep_url = _norm_url(api.base_url)
        self.request(
            lambda: api.view(sid),
            lambda view: self._activate_view(view, force_reload=force_network, endpoint_url=ep_url),
            "正在打开所选结构…",
            domain="primary",
            latest_wins=True,
        )

    def restore_session_history(self):
        api = self.api
        if api is not None:
            self.request(
                api.session_history,
                lambda catalog: self._choose_session_history(api, catalog),
                "正在读取会话历史…",
                lambda error: self._choose_session_history(api, {}, str(error)),
                domain="history",
            )

    def _choose_session_history(self, api, catalog, error=None):
        from .session_history import SessionHistoryDialog

        if api is not self.api:
            return

        def workspace_loader(workspace_id, on_loaded, on_error):
            def _fetch():
                try:
                    data = api.workspace(workspace_id)
                except Exception as err:
                    on_error(err)
                    return
                on_loaded(data)

            threading.Thread(target=_fetch, daemon=True, name="rfd4-ws-nodes").start()

        dialog = SessionHistoryDialog(self, catalog, error, workspace_loader=workspace_loader)
        if dialog.exec_() != QtWidgets.QDialog.Accepted or api is not self.api:
            return
        choice = dialog.selected()
        if not choice:
            return
        kind = choice[0]
        ep_url = _norm_url(api.base_url)
        if kind == "session":
            _, identity, name = choice
            self.request(
                lambda: api.view(identity),
                lambda view: self._restore_history_view(view, name, endpoint_url=ep_url),
                "正在恢复保存的会话…",
                domain="primary",
                latest_wins=True,
            )
        elif kind == "workspace_node":
            _, workspace_id, node, as_input = choice
            self._open_workspace_node(api, workspace_id, node, as_input)
        else:
            _, identity, _name = choice
            self.request(
                lambda: api.workspace(identity),
                lambda workspace: self._choose_workspace_structure(api, identity, workspace),
                "正在读取保存的结构…",
                domain="history",
            )

    def _open_workspace_node(self, api, workspace_id, node, as_input: bool):
        ep_url = _norm_url(api.base_url)

        def restore():
            opened = api.open_workspace_structure(workspace_id, node["id"], as_input)
            return api.view(opened["session_id"])

        def restored(view):
            self._restore_history_view(
                view,
                view.get("name") if as_input else node.get("name"),
                endpoint_url=ep_url,
            )
            if node.get("kind") in ("input", "output") and not as_input:
                self.feedback_bar.show_transient("已恢复保存的结构（可在恢复会话时勾选“作为新输入打开”）。")

        self.request(restore, restored, "正在恢复保存的结构…", domain="primary", latest_wins=True)

    def _choose_workspace_structure(self, api, identity, workspace):
        from .session_history import WorkspaceStructureDialog

        if api is not self.api:
            return
        nodes = workspace.get("nodes", [])
        if not nodes:
            raise ValueError("此工作区没有可恢复的结构。")
        node, as_input = nodes[0], False
        if len(nodes) > 1 or node.get("kind") in ("input", "output"):
            dialog = WorkspaceStructureDialog(self, workspace)
            if dialog.exec_() != QtWidgets.QDialog.Accepted or api is not self.api:
                return
            node, as_input = dialog.nodes.currentData(), dialog.as_input.isChecked()
        self._open_workspace_node(api, identity, node, as_input)

    def _restore_history_view(self, view, label, *, endpoint_url: Optional[str] = None):
        self._activate_view(view, label or None, operation="open", endpoint_url=endpoint_url)
        self.feedback_bar.show_transient("已恢复会话 · r%s" % view["revision"])

    def reload_view(self):
        if self.current:
            self.open_session(self.current, force_network=True)

    # ------------------------------------------------------------------ Live Selection & Low-Friction Editing

    def _reset_contig(self):
        self._brush_timer.stop()
        self._board_bound = False
        self._selection_contexts.clear()
        self.contig_board.set_view({}, ())
        with QtCore.QSignalBlocker(self.selection):
            self.selection.setText("sele")

    def _refresh_contig(self, view):
        self._brush_timer.stop()
        sid = view["session_id"]
        board = self.contig_board
        if board.session_id != sid:
            if board.session_id:
                self._selection_contexts[board.session_id] = self.selection.text(), self._board_bound
            expression, self._board_bound = self._selection_contexts.get(sid, ("sele", False))
            with QtCore.QSignalBlocker(self.selection):
                self.selection.setText(expression)
        atoms = extract_atoms_meta_from_pymol(
            self.bridge.objects[sid], view["atom_ids"], self.bridge.placeholder_atom_ids(sid),
        )
        board.set_view(view, atoms, self.capabilities.get("conditions"), layers=self.preview_layers)
        if self._board_bound and board.active_track:
            self._select_contig()
        else:
            self._seen_sele = self._sele_signature()
            self._refresh_live_selection(force=True, keep_empty=True)

    def _edit_contig(self, operations, message):
        board = self.contig_board
        if self.current != board.session_id or self._active_local_key:
            return
        self.edit_batch_operations(operations, message, operation_tag="contig",
                                   target_sid=board.session_id, target_revision=board.revision)

    def _queue_brush(self):
        if not self._brush_timer.isActive():
            self._brush_timer.start()

    def _select_contig(self, *, commit=True):
        """Coalesce previews. Mouse release always writes the exact final selection."""
        self._brush_timer.stop()
        board = self.contig_board
        if not self.current or self.current != board.session_id or self._active_local_key:
            return
        try:
            obj = self.bridge.objects[self.current]
            atom_ids = self.sessions[self.current]["view"]["atom_ids"]
            if board.active_block is not None:
                indices = board.active_block.atom_indices
                block = board.active_block
                if block.kind == "ligand" and block.chain_id.isalnum() and block.res_id.isdecimal():
                    expression = f"chain {block.chain_id} and resi {block.res_id}"
                else:
                    expression = "id " + "+".join(str(atom_ids[i]) for i in indices)
            else:
                span = board.active_track, board.start_pos, board.end_pos
                indices = range_indices(*span)
                expression = build_pymol_selection_expr(*span, atom_ids=atom_ids)
            if not indices:
                return
            # Keep the field readable. A ligand may share the same chain and resi.
            if len(expression) > 1000 or cmd.select("sele", f"(%{obj}) and ({expression})") != len(indices):
                cmd.select_list("sele", obj, [atom_ids[i] for i in indices], mode="id", quiet=1)
                expression = "sele"
            cmd.enable("sele")
            with QtCore.QSignalBlocker(self.selection):
                self.selection.setText(expression)
            self._board_bound = True
            self._seen_sele = self._sele_signature()
            if commit:
                self._refresh_live_selection(force=True, sync_board=False)
        except Exception as error:
            self._error(error)

    @staticmethod
    def _sele_signature():
        return tuple(cmd.index("?sele"))

    def _selection_text_changed(self):
        self._brush_timer.stop()
        self._board_bound = False
        self._seen_sele = self._sele_signature()
        self._refresh_live_selection(force=True)

    def _poll_live_selection(self):
        if not self.current or self.current not in self.sessions or self._applying_result:
            return
        if not self.isVisible() or self._brush_timer.isActive() or self._active_local_key:
            return
        # A full PyMOL model read is only needed when a picking gesture changes
        # the selection. Keep the slower refresh for arbitrary dynamic expressions.
        follows_sele = self._board_bound or self.selection.text().strip() == "sele"
        interval = 150 if follows_sele and self.tabs.currentIndex() == 1 else 650
        if self.selection_timer.interval() != interval:
            self.selection_timer.setInterval(interval)
        if follows_sele and self._seen_sele == self._sele_signature():
            return
        self._refresh_live_selection(force=False)

    def _clear_selection(self):
        self._board_bound = False
        self._brush_timer.stop()
        try:
            if "sele" in cmd.get_names("selections"):
                cmd.delete("sele")
        except Exception:
            pass
        self.selection.setText("sele")
        self._refresh_live_selection(force=True)
        self.feedback_bar.show_transient("已清空当前选择。")

    def _sync_apply_button(self, *_):
        if self.edit_mode.currentIndex() == 0:
            key = self.conditions._key()
            if getattr(self.conditions, "_drawer_open", False) and key in self.conditions._conditions:
                text = f"应用「{_label(key, self.conditions._conditions[key])}」"
            else:
                text = "应用条件"
            role = "primary"
        else:
            text = self.operations.current_action_label()
            role = "danger" if self.operations.is_destructive_active() else "primary"
        self.apply_button.setText(text)
        if self.apply_button.property("role") != role:
            self.apply_button.setProperty("role", role)
            style = self.apply_button.style()
            if style is not None:
                style.unpolish(self.apply_button)
                style.polish(self.apply_button)

    def _refresh_live_selection(self, force: bool = False, *, sync_board=True, keep_empty=False):
        if not self.current or self.current not in self.sessions:
            self.selection_summary.setText("未打开输入")
            self.conditions.set_selection_layers([])
            self.operations.set_selection_context(atom_count=0, residue_count=0, chain_count=0, has_ligands=False)
            return
        if sync_board and not self._brush_timer.isActive():
            live_sele = self._sele_signature()
            if live_sele != self._seen_sele:
                self._seen_sele = live_sele
                self._board_bound = False
                with QtCore.QSignalBlocker(self.selection):
                    self.selection.setText("sele")
        expr = self.selection.text().strip()
        scope = self.scope.currentData() or "residue"
        info = self.bridge.inspect_selection_live(self.current, expr, scope=scope)
        sig = (self.current, expr, scope, tuple(info["indices"]), len(self.preview_layers))
        if not force and sig == self._last_live_selection_sig:
            return
        self._last_live_selection_sig = sig
        if sync_board and (info["indices"] or not keep_empty):
            self.contig_board.sync_selection(info["indices"])
        self.selection_summary.setText(info["summary"])
        matching = find_layers_for_indices(self.preview_layers, info["indices"], with_counts=True)
        self.conditions.set_selection_layers(matching)

        has_ligands = False
        obj_name = self.bridge.objects.get(self.current)
        if obj_name and obj_name in cmd.get_names("objects"):
            try:
                has_ligands = bool(cmd.count_atoms(f"model {obj_name} and hetatm and not solvent"))
            except Exception:
                has_ligands = False
        self.operations.set_selection_context(
            atom_count=int(info.get("atom_count", len(info.get("indices", ())))),
            residue_count=int(info.get("residue_count", 0)),
            chain_count=int(info.get("chain_count", 0)),
            chains=info.get("chains", ()),
            has_ligands=has_ligands,
        )

    def _selection_indices(self):
        if not self.current:
            raise ValueError("请先打开输入。")
        return self.bridge.selected_indices(
            self.current,
            self.selection.text().strip(),
            allow_rigid_move=True,
        )

    def inspect_selection(self):
        try:
            self._refresh_live_selection(force=True)
        except Exception as error:
            self._error(error)

    def select_annotation(self, item, column=0):
        try:
            indices = item.data(0, QtCore.Qt.UserRole)
            if indices is not None and self.current:
                self.selection.setText(
                    self.bridge.select_indices(self.current, indices, allow_rigid_move=True)
                )
                self._refresh_live_selection(force=True)
        except Exception as error:
            self._error(error)

    def _current_selection_indices_safe(self, *, expand_scope: bool = False) -> list[int]:
        expression = self.selection.text().strip()
        if expression == "sele" and "sele" not in cmd.get_names("selections"):
            return []
        if expand_scope:
            scope = self.scope.currentData() or "residue"
            if hasattr(self.bridge, "selected_indices_for_scope"):
                return self.bridge.selected_indices_for_scope(
                    self.current, expression, scope=scope, allow_rigid_move=True
                )
            info = self.bridge.inspect_selection_live(self.current, expression, scope=scope)
            return list(info.get("indices") or [])
        return self.bridge.selected_indices(self.current, expression, allow_rigid_move=True)

    def _clear_draft_and_redraw(self, sid: Optional[str] = None):
        self.preview.set_draft_layers(())
        target = sid or self.current
        if self.preview_button.isChecked() and target and self.current == target and target in self.sessions:
            try:
                self.preview.draw(
                    target,
                    self.sessions[target]["view"],
                    self._selected_layers_from_tree() or None,
                    self.preview_layers,
                )
            except Exception:
                pass

    def _on_quick_condition(self, cond_key: str, quick_payload: dict):
        """1-click quick condition apply/clear from ConditionEditor chips."""
        draft_set = False
        sid = self.current
        try:
            if not sid or sid not in self.sessions:
                raise ValueError("请先打开输入结构。")
            indices = self._current_selection_indices_safe()
            if not indices:
                raise ValueError("请先在 PyMOL 中选择至少一个原子或残基。")
            view = self.sessions[sid]["view"]
            scope = self.scope.currentData() or "residue"
            enabled = bool(quick_payload.get("enabled", True))
            value = quick_payload.get("value")
            payload = {
                "atom_indices": indices,
                "scope": scope,
                "expected_revision": view["revision"],
                "condition": cond_key,
                "enabled": enabled,
                "value": value,
            }
            if enabled and self.preview_button.isChecked():
                draft = Layer(
                    cond_key,
                    _label(cond_key, self.capabilities.get("conditions", {}).get(cond_key, {})),
                    "同步中…",
                    tuple(indices),
                    draft=True,
                    layer_id=f"draft:{cond_key}",
                )
                try:
                    self.preview.set_draft_layers((draft,), sid=sid, revision=view["revision"])
                except TypeError:
                    self.preview.set_draft_layers((draft,))
                draft_set = True
                self.preview.draw(
                    sid,
                    view,
                    self._selected_layers_from_tree() or None,
                    self.preview_layers,
                )
            dispatched = self.edit_operation("conditions", payload)
            if draft_set and not dispatched:
                self._clear_draft_and_redraw(sid)
        except Exception as error:
            if draft_set:
                self._clear_draft_and_redraw(sid)
            self._error(error)

    def _on_remove_selection_condition(self, key: str, layer):
        """1-click remove condition from ActiveModeChipBar using unified scope-expanded live intersection."""
        try:
            if not self.current or self.current not in self.sessions:
                return
            if not getattr(layer, "editable", False):
                self.feedback_bar.show_transient("该条件图层不支持通过选区芯片移除。")
                return
            view = self.sessions[self.current]["view"]
            scope = self.scope.currentData() or "residue"
            # Always re-read live scope-expanded selection (unified with chip display!) for ALL condition types
            live_indices = self._current_selection_indices_safe(expand_scope=True)
            layer_indices = getattr(layer, "indices", ())
            intersect = sorted(set(live_indices) & set(layer_indices))
            if not intersect:
                self.feedback_bar.show_transient("当前选区与该条件图层无交集，未执行移除。")
                self._refresh_live_selection(force=True)
                return

            if key == "restraints" and getattr(layer, "pair", ()):
                operation, payload = self.conditions.build_remove_action(
                    key,
                    [],
                    scope,
                    view["revision"],
                    pair=layer.pair,
                )
                self.edit_operation(operation, payload)
                return
            if key in ("chain_centroid", "centroid") and getattr(layer, "chain", ""):
                operation, payload = self.conditions.build_remove_action(
                    key,
                    [],
                    scope,
                    view["revision"],
                    chain=layer.chain,
                )
                self.edit_operation(operation, payload)
                return

            # Use exact atom-level intersection so sibling enum values in the same residue/selection are untouched!
            operation, payload = self.conditions.build_remove_action(
                key,
                intersect,
                "atom",
                view["revision"],
                chain=getattr(layer, "chain", ""),
            )
            self.edit_operation(operation, payload)
        except Exception as error:
            self._error(error)

    def apply_edit(self):
        try:
            if not self.current or self.current not in self.sessions:
                raise ValueError("请先打开输入。")
            self.bridge.assert_current(self.current, allow_rigid_move=True)
            if self.edit_mode.currentIndex() == 1 and self.operations.is_guided_workflow():
                wf_id, params = self.operations.guided_workflow_spec()
                self._on_guided_workflow(wf_id, params)
                return
            indices = self._current_selection_indices_safe()
            view = self.sessions[self.current]["view"]
            editor = self.conditions if self.edit_mode.currentIndex() == 0 else self.operations
            operation, payload = editor.action(indices, self.scope.currentData(), view["revision"])
            self.edit_operation(operation, payload)
        except Exception as error:
            self._error(error)

    def _on_quick_recipe(self, recipe_id: str):
        """1-click compound role recipe (Hold Fixed, Backbone Only, Redesign, Keep Sequence)."""
        try:
            sid = self.current
            if not sid or sid not in self.sessions:
                raise ValueError("请先打开输入结构。")
            indices = self._current_selection_indices_safe()
            if not indices:
                raise ValueError("请先在 PyMOL 中选择至少一个原子或残基。")
            view = self.sessions[sid]["view"]
            scope = self.scope.currentData() or "residue"
            ops, summary_msg = build_role_recipe_ops(
                recipe_id,
                indices,
                scope,
                view["revision"],
                schema_conditions=self.capabilities.get("conditions"),
            )
            self.edit_batch_operations(ops, summary_msg, operation_tag=f"recipe:{recipe_id}")
        except Exception as error:
            self._error(error)

    def _on_quick_operation(self, op_id: str, payload: dict):
        """1-click direct structure operation from OperationEditor chips."""
        try:
            sid = self.current
            if not sid or sid not in self.sessions:
                raise ValueError("请先打开输入结构。")
            view = self.sessions[sid]["view"]
            req_payload = dict(payload or {})
            if op_id == "conditions/reset":
                ok = confirm_destructive(
                    self,
                    "重置全部设计条件",
                    "此操作将清除整个结构上的所有设计条件并恢复服务端默认值（可通过「撤销」恢复）。是否继续？",
                    confirm_text="确认重置",
                    cancel_text="取消",
                )
                if not ok:
                    return
                req_payload["expected_revision"] = int(view["revision"])
            self.edit_operation(op_id, req_payload)
        except Exception as error:
            self._error(error)

    def _on_guided_workflow(self, workflow_id: str, params: dict):
        """Run compound guided workflows ported from AtomWorks Studio Web."""
        try:
            sid = self.current
            if not sid or sid not in self.sessions:
                raise ValueError("请先打开输入结构。")
            if workflow_id == "combine_local_cif":
                self._combine_local_cif()
                return
            obj_name = self.bridge.assert_current(sid, allow_rigid_move=True)
            view = self.sessions[sid]["view"]
            atom_ids = view.get("atom_ids") or []
            placeholders = getattr(self.bridge, "placeholders", {}).get(sid, ())
            atoms_meta = extract_atoms_meta_from_pymol(obj_name, atom_ids, placeholders)

            if workflow_id == "replace_with_segment":
                indices = self._current_selection_indices_safe(expand_scope=True)
                ops, summary_msg = build_replace_with_segment_ops(
                    atoms_meta,
                    indices,
                    minimum=int(params.get("minimum", 5)),
                    maximum=int(params.get("maximum", 15)),
                )
            elif workflow_id == "scaffold_motif":
                indices = self._current_selection_indices_safe(expand_scope=True)
                ops, summary_msg = build_motif_scaffold_ops(
                    atoms_meta,
                    indices,
                    int(view["revision"]),
                    spread=float(params.get("spread", 0.25)),
                    sidechains_only=bool(params.get("sidechains_only", False)),
                    unindexed=bool(params.get("unindexed", False)),
                    total_min=params.get("total_min"),
                    total_max=params.get("total_max"),
                )
            elif workflow_id == "design_around_ligand":
                ops, summary_msg = build_ligand_binder_ops(
                    atoms_meta,
                    int(view["revision"]),
                    remove_protein=bool(params.get("remove_protein", True)),
                    pose_fixed=bool(params.get("pose_fixed", True)),
                    minimum=int(params.get("minimum", 100)),
                    maximum=int(params.get("maximum", 150)),
                    chain_type=str(params.get("chain_type") or "polypeptide(L)"),
                )
            else:
                raise ValueError(f"未知的引导式流程：{workflow_id}")
            self.edit_batch_operations(ops, summary_msg, operation_tag=f"workflow:{workflow_id}")
        except Exception as error:
            self._error(error)

    def _combine_local_cif(self):
        """Import a local CIF/PDB into a temporary session on the same endpoint and combine into active session."""
        sid = self.current
        if not sid or sid not in self.sessions:
            raise ValueError("请先打开输入结构。")
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "选择要合并的结构文件", "", "结构文件 (*.cif *.mmcif *.pdb)"
        )
        if not path:
            return
        file = Path(path)
        if file.stat().st_size > 32 * 1024 * 1024:
            raise ValueError("输入超过 32 MiB。")
        if file.suffix.lower() == ".pdb":
            temp_obj = f"_rfd4_combine_{uuid.uuid4().hex[:8]}"
            try:
                cmd.load(str(file), temp_obj, state=1)
                cif_text = cmd.get_str("cif", f"model {temp_obj}", state=1)
            finally:
                if temp_obj in cmd.get_names("objects"):
                    cmd.delete(temp_obj)
        else:
            cif_text = file.read_text(encoding="utf-8")

        ep_url = self._endpoint_for_session(sid)
        api = self._api_for_endpoint(ep_url)
        revision = int(self.sessions[sid]["view"]["revision"])
        parse_opts = self.parse_options()

        def combine_work():
            tmp = api.create_session(cif=cif_text, name=file.name, parse_options=parse_opts)
            tmp_sid = tmp["session_id"]
            res = api.edit(sid, revision, "combine", {"session_ids": [tmp_sid]})
            if isinstance(res, dict) and "cif" in res and "atom_ids" in res and "structure" in res:
                return res
            return api.view(res["session_id"])

        def done(view):
            still_active = (self.current == sid)
            self._activate_view(view, operation="combine", payload={"file": file.name}, endpoint_url=ep_url, make_current=still_active)
            self.feedback_bar.show_transient(f"已合并本地结构：{file.name}")

        self.request(
            combine_work,
            done,
            f"正在导入并合并 {file.name}…",
            domain="edit",
        )

    def _on_aux_action(self, action_id: str):
        """Handle PyMOL-native helper actions triggered from OperationEditor forms."""
        try:
            display_key = self.active_display_key()
            if not display_key or display_key not in self.bridge.objects:
                raise ValueError("请先打开一个结构。")
            obj = self.bridge.objects[display_key]
            if obj not in cmd.get_names("objects"):
                raise ValueError("当前 PyMOL 对象不存在，请重新同步。")

            if action_id == "measure_distance":
                if not self.current or self.current not in self.sessions:
                    raise ValueError("请先打开输入结构。")
                indices = self._current_selection_indices_safe(expand_scope=False)
                if len(indices) != 2:
                    raise ValueError(f"读取距离需要恰好选择 2 个原子（当前已选 {len(indices)} 个）。")
                atom_ids = self.sessions[self.current]["view"]["atom_ids"]
                id1, id2 = atom_ids[indices[0]], atom_ids[indices[1]]
                dist = float(cmd.get_distance(f"model {obj} and id {id1}", f"model {obj} and id {id2}"))
                self.operations.set_measured_distance(dist)
                self.feedback_bar.show_transient(f"已读取当前原子距离：{dist:.3f} Å")
            elif action_id == "inspect_bonds":
                expr = self.selection.text().strip() or "sele"
                if expr == "sele" and "sele" not in cmd.get_names("selections"):
                    raise ValueError("请先在 PyMOL 中选择至少一个原子。")
                sel_ids: set[int] = set()
                cmd.iterate(f"({expr}) and model {obj}", "out.add(int(ID))", space={"out": sel_ids})
                if not sel_ids:
                    raise ValueError("当前选择在目标结构中未命中任何原子。")
                model = cmd.get_model(f"model {obj}")
                lines = []
                for bond in model.bond:
                    a1 = model.atom[bond.index[0]]
                    a2 = model.atom[bond.index[1]]
                    if int(a1.id) in sel_ids or int(a2.id) in sel_ids:
                        lines.append(
                            f"{a1.chain}:{a1.resn}{a1.resi}.{a1.name} (id {a1.id}) "
                            f"-[{bond.order}]- "
                            f"{a2.chain}:{a2.resn}{a2.resi}.{a2.name} (id {a2.id})"
                        )
                text = "\n".join(lines) if lines else "所选原子未检测到共价连接键。"
                self._set_report(text, len(lines))
                self.report_toggle.setText(f"详情 · {len(lines)} 条键")
                self.feedback_bar.show_transient(f"检测到 {len(lines)} 条相关连接键（已写入详情）")
            elif action_id == "toggle_charges":
                self._charges_shown = not self._charges_shown
                if self._charges_shown:
                    cmd.label(
                        f"model {obj}",
                        "('%+d' % formal_charge) if formal_charge else ''",
                    )
                    self.feedback_bar.show_transient("已显示非零形式电荷标签")
                else:
                    cmd.label(f"model {obj}", "''")
                    self.feedback_bar.show_transient("已隐藏形式电荷标签")
        except Exception as error:
            self._error(error)

    def edit_batch_operations(
        self,
        operations: list[tuple[str, dict]],
        success_msg: str,
        *,
        operation_tag: str = "batch",
        target_sid: Optional[str] = None,
        target_revision: Optional[int] = None,
        target_endpoint: Optional[str] = None,
    ) -> bool:
        """Execute a multi-step compound edit atomically via ApiClient.edit_batch (P2 or P1 fallback)."""
        sid = target_sid or self.current
        if not sid or sid not in self.sessions:
            self._error(ValueError("请先打开输入。"))
            return False
        ep_url = _norm_url(target_endpoint or self._endpoint_for_session(sid))
        try:
            api = self._api_for_endpoint(ep_url)
            self.bridge.assert_current(sid, allow_rigid_move=True)
        except Exception as error:
            self._error(error)
            return False
        revision = int(target_revision) if target_revision is not None else int(self.sessions[sid]["view"]["revision"])

        def run_batch():
            atomic = operation_tag == "contig" and len(operations) > 1 and any(
                op == "delete" for op, _ in operations
            )
            res = api.edit_batch(sid, revision, operations, require_atomic=atomic)
            if isinstance(res, dict) and "cif" in res and "atom_ids" in res and "structure" in res:
                return res
            return api.view(res.get("session_id", sid))

        def done(view):
            self.preview.set_draft_layers(())
            still_active = (self.current == sid)
            self._activate_view(
                view,
                operation=operation_tag,
                payload={"steps": len(operations)},
                endpoint_url=ep_url,
                make_current=still_active,
            )
            if still_active:
                self.feedback_bar.show_transient(success_msg)
                if operation_tag != "contig" and not self.preview_button.isChecked() and not self._preview_user_closed:
                    self.preview_button.setChecked(True)
            else:
                self.feedback_bar.show_transient(f"后台会话已完成更新：{success_msg}")

        return self.request(
            run_batch,
            done,
            f"正在执行批量编辑（{len(operations)} 步）…",
            domain="edit",
        )

    def edit_operation(
        self,
        operation,
        payload,
        *,
        target_sid: Optional[str] = None,
        target_revision: Optional[int] = None,
        target_scope: Optional[str] = None,
        target_endpoint: Optional[str] = None,
    ) -> bool:
        sid = target_sid or self.current
        if not sid or sid not in self.sessions:
            self._clear_draft_and_redraw(sid)
            self._error(ValueError("请先打开输入。"))
            return False
        ep_url = _norm_url(target_endpoint or self._endpoint_for_session(sid))
        if _norm_url(self._endpoint_for_session(sid)) != ep_url:
            self._clear_draft_and_redraw(sid)
            self._error(ValueError("目标会话归属节点已变化，已取消本次编辑。"))
            return False
        try:
            api = self._api_for_endpoint(ep_url)
        except Exception as error:
            self._clear_draft_and_redraw(sid)
            self._error(error)
            return False

        if operation != "undo":
            try:
                self.bridge.assert_current(sid, allow_rigid_move=True)
            except Exception as error:
                self._clear_draft_and_redraw(sid)
                self._error(error)
                return False

        revision = (
            int(target_revision)
            if target_revision is not None
            else int(self.sessions[sid]["view"]["revision"])
        )
        scope = target_scope if target_scope is not None else (self.scope.currentData() or "residue")

        def clear_draft_and_redraw():
            self._clear_draft_and_redraw(sid)

        def edit():
            resolved_payload = dict(payload)
            if operation in ("delete", "charges", "chains"):
                resolved = api.request(
                    "POST",
                    "/api/sessions/%s/selections/resolve" % sid,
                    {"atom_indices": payload["atom_indices"], "scope": scope},
                )
                resolved_payload["atom_indices"] = resolved["atom_indices"]
            result = api.edit(sid, revision, operation, resolved_payload)
            if isinstance(result, dict) and "cif" in result and "atom_ids" in result and "structure" in result:
                return result
            return api.view(result["session_id"])

        def edited(view):
            self.preview.set_draft_layers(())
            still_active = (self.current == sid)
            try:
                delta_msg = self._activate_view(
                    view,
                    operation=operation,
                    payload=payload,
                    endpoint_url=ep_url,
                    make_current=still_active,
                )
            except Exception:
                try:
                    self._clear_draft_and_redraw(sid)
                except Exception:
                    try:
                        self.preview.clear(restore_default_style=True)
                    except Exception:
                        pass
                raise
            msg = delta_msg or ("修改已保存到修订 r%s" % view["revision"])
            if still_active:
                if operation != "undo":
                    bound_rev = int(view["revision"])

                    def _undo_bound():
                        if self.current != sid or sid not in self.sessions:
                            self.feedback_bar.show_transient("已切换到其他输入，无法撤销旧会话的该步操作。")
                            return
                        if int(self.sessions[sid]["view"]["revision"]) != bound_rev:
                            self.feedback_bar.show_transient("当前结构已有更新修订，请直接点击「撤销」按钮。")
                            return
                        self.edit_operation(
                            "undo",
                            {},
                            target_sid=sid,
                            target_revision=bound_rev,
                            target_scope=scope,
                            target_endpoint=ep_url,
                        )

                    self.feedback_bar.show_transient(msg, action_text="撤销", on_action=_undo_bound)
                else:
                    self.feedback_bar.show_transient(msg)
                if (
                    operation in ("conditions", "groups", "centroids", "distance-restraints")
                    and not self.preview_button.isChecked()
                    and not self._preview_user_closed
                ):
                    self.preview_button.setChecked(True)
            else:
                self.feedback_bar.show_transient(f"后台会话已完成更新：{msg}")

        def failed(error):
            clear_draft_and_redraw()
            status_code = getattr(error, "status", None)
            detail = getattr(error, "detail", None)
            if (
                status_code == 409
                and isinstance(detail, dict)
                and detail.get("code") == "target_discard_confirmation_required"
            ):
                try:
                    server_rev = int(detail["revision"])
                except (KeyError, TypeError, ValueError):
                    server_rev = None
                if server_rev is None or server_rev != int(revision):
                    self._error(
                        ValueError(
                            f"服务端修订已变为 r{server_rev}（原请求为 r{revision}），不能重放旧选区索引；请重载最新结构后重试。"
                        )
                    )
                    return
                if (
                    self.current != sid
                    or sid not in self.sessions
                    or _norm_url(self._endpoint_for_session(sid)) != ep_url
                    or int(self.sessions[sid]["view"]["revision"]) != int(revision)
                ):
                    self._error(ValueError("原编辑会话或修订已变化，已取消 409 目标清除确认。"))
                    return
                confirm_conn_gen = self._connection_gen
                if confirm_destructive(
                    self,
                    "此修改会清除已有目标",
                    str(error),
                    confirm_text="清除目标并继续",
                    cancel_text="取消",
                    detail="确认后将放弃已有目标设置并应用当前修改。",
                ):
                    if (
                        self._closed
                        or self._connection_gen != confirm_conn_gen
                        or self.current != sid
                        or sid not in self.sessions
                        or _norm_url(self._endpoint_for_session(sid)) != ep_url
                        or int(self.sessions[sid]["view"]["revision"]) != int(revision)
                    ):
                        self._error(ValueError("确认期间连接、输入或修订已变化，已中止重试。"))
                        return
                    confirmed = dict(payload, allow_target_discard=True, expected_revision=int(revision))
                    self.edit_operation(
                        operation,
                        confirmed,
                        target_sid=sid,
                        target_revision=int(revision),
                        target_scope=scope,
                        target_endpoint=ep_url,
                    )
                    return
            self._error(error)

        return self.request(
            edit,
            edited,
            "正在保存修改…",
            failed,
            domain="edit",
            on_discard=clear_draft_and_redraw,
        )

    def open_revision_history(self):
        if not self.current or self.current not in self.sessions:
            self._error(ValueError("请先打开一个输入结构。"))
            return
        sid = self.current
        label = self.sessions[sid]["label"]

        def _save_preset(target_sid, name, desc):
            use_sid = target_sid if target_sid in self.sessions else self.current
            if not use_sid or use_sid not in self.sessions:
                raise ValueError("当前没有可保存预设的活动会话。")
            opts = self.generation_options()
            extracted = extract_preset_from_view(self.sessions[use_sid]["view"], opts)
            return self.preset_store.save_preset(
                name,
                extracted["generation_options"],
                extracted["condition_rules"],
                description=desc,
                extra_tokens=self._collect_known_tokens(),
            )

        def _apply_preset(preset):
            opts = preset.get("generation_options") or {}
            if "thinking" in opts:
                idx = self.thinking.findData(opts["thinking"])
                if idx >= 0:
                    self.thinking.setCurrentIndex(idx)
            if "samples" in opts:
                self.samples.setValue(int(opts["samples"]))
            if opts.get("backbone_k") is not None:
                self.backbone_k.setValue(float(opts["backbone_k"]))
            if opts.get("latent_k") is not None:
                self.latent_k.setValue(float(opts["latent_k"]))
            if "partial_diffusion" in opts:
                self.partial.setChecked(bool(opts["partial_diffusion"]))
            if opts.get("partial_diffusion_percent") is not None:
                self.partial_percent.setValue(float(opts["partial_diffusion_percent"]))
            stride = int(opts.get("trajectory_stride") or 0)
            self.save_trajectory.setChecked(stride > 0)
            if stride > 0:
                self.trajectory_stride.setValue(stride)
            self._on_generation_params_changed()

            # Also apply saved condition rules if included and user enabled them
            rules = preset.get("condition_rules") or []
            apply_rules = bool(preset.get("_apply_condition_rules", False))
            if apply_rules and rules and self.current and self.current in self.sessions:
                view = self.sessions[self.current]["view"]
                max_idx = len(view.get("atom_ids") or ())
                ops = []
                for rule in rules:
                    cond = rule.get("condition")
                    indices = [int(i) for i in (rule.get("atom_indices") or ()) if 0 <= int(i) < max_idx]
                    if not cond or not indices:
                        continue
                    val = rule.get("value")
                    ops.append((
                        "conditions",
                        {
                            "condition": cond,
                            "atom_indices": indices,
                            "scope": "atom",
                            "expected_revision": int(view["revision"]),
                            "enabled": True,
                            "value": None if isinstance(val, bool) else val,
                        },
                    ))
                if ops:
                    self.edit_batch_operations(
                        ops,
                        f"已应用预设「{preset.get('name', '')}」的 {len(ops)} 条设计条件规则",
                        operation_tag="preset_rules",
                    )

        if self._revision_dialog is not None:
            self._revision_dialog.close()
        self._revision_dialog = RevisionHistoryDialog(
            self,
            session_id=sid,
            session_label=label,
            timeline=self.timeline,
            preset_store=self.preset_store,
            on_save_preset=_save_preset,
            on_apply_preset=_apply_preset,
        )
        self._revision_dialog.show()
        self._revision_dialog.raise_()

    def validate_input(self):
        if self.current and self.current in self.sessions:
            sid = self.current
            try:
                api = self._api_for_session(sid)
            except Exception as error:
                self._error(error)
                return

            def validated(result):
                issues = result.get("issues", []) if isinstance(result, dict) else result
                errors = self._issues_report(issues, "完整输入验证通过。")
                self.feedback_bar.show_transient(
                    "验证错误 · %d 项" % len(issues) if errors else "验证完成 · %d 项提示" % len(issues)
                )

            self.request(
                lambda: api.request("POST", "/api/sessions/%s/validate?full=true" % sid, {}),
                validated,
                "正在完整验证输入…",
                domain="validate",
            )

    # ------------------------------------------------------------------ Generation & Multi-GPU Sharding

    def generation_options(self):
        try:
            seed = int(self.seed.text())
        except ValueError:
            raise ValueError("Seed 必须是 0 到 4294967295 的整数。") from None
        if not 0 <= seed < 2**32:
            raise ValueError("Seed 必须是 0 到 4294967295 的整数。")
        result = {
            "thinking": self.thinking.currentData(),
            "samples": self.samples.value(),
            "seed": seed,
            "backbone_k": self.backbone_k.value(),
            "latent_k": self.latent_k.value(),
            "partial_diffusion": self.partial.isChecked(),
            "partial_diffusion_percent": self.partial_percent.value(),
            "trajectory_stride": self.trajectory_stride.value() if self.save_trajectory.isChecked() else 0,
        }
        backend = self.backend.currentData()
        if backend and backend != "default":
            result["backend"] = backend
        return result

    def _bump_seed(self):
        try:
            current_seed = int(self.seed.text())
        except ValueError:
            current_seed = 42
        self.seed.setText(str(suggest_next_seed(current_seed, self.samples.value())))

    def _on_generation_params_changed(self, *_):
        self._update_preview_config()
        try:
            options = self.generation_options()
            set_inline_validity(self.seed, True)
        except ValueError as err:
            set_inline_validity(self.seed, False, str(err))
            self.shard_plan_label.setText(str(err))
            self.duplicate_hint.hide()
            return

        targets = self._selected_generation_targets()
        if targets:
            plans = plan_shards(options["samples"], options["seed"], targets, max_per_shard=8)
            unique_backends = len({(p["endpoint_url"], p["backend_id"]) for p in plans})
            self.shard_plan_label.setText(
                f"调度计划：拆为 {len(plans)} 个并行分片 → {unique_backends} 个后端（总计 {options['samples']} 个设计）"
            )
        else:
            self.shard_plan_label.setText("未选择计算后端：请勾选至少一个后端或开启自动全部并行")

        if self.current and self.current in self.sessions and targets:
            rev = self.sessions[self.current]["view"]["revision"]
            fp = compute_fingerprint(self.current, rev, options, targets=targets, max_per_shard=8)
            dup = self.job_manager.find_duplicate(fp)
            if dup is not None:
                self.duplicate_hint.setText(
                    f"⚠ 与「{dup.label}」(r{dup.input_revision}, seed={options['seed']}) 的实际分片计划完全相同，建议点「换新 Seed」"
                )
                self.duplicate_hint.set_error(True)
                self.duplicate_hint.show()
                return
        self.duplicate_hint.hide()

    def generate(self):
        if not self.current or self.current not in self.sessions:
            return
        try:
            self.bridge.assert_current(self.current, allow_rigid_move=True)
            view = self.sessions[self.current]["view"]
            options = self.generation_options()
            targets = self._selected_generation_targets()
            if not targets:
                raise ValueError("请至少勾选一个计算后端，或启用「自动并行使用全部已连接后端」。")
            defaults = _centroid_defaults(view.get("structure", {}))
            self._api_for_session(self.current)
        except Exception as error:
            self._error(error)
            return
        if defaults:
            self._fill_generation_centroids(self.current, view["revision"], options, targets, defaults)
        else:
            self._submit_generation(self.current, view["revision"], options, targets)

    def _fill_generation_centroids(self, sid, revision, options, targets, defaults):
        try:
            api = self._api_for_session(sid)
        except Exception as error:
            self._error(error)
            return
        ep_url = _norm_url(api.base_url)
        chains = "、".join(item["chain"] for item in defaults)

        def fill():
            updated_revision = revision
            error = None
            try:
                for item in defaults:
                    result = api.edit(
                        sid,
                        updated_revision,
                        "centroids",
                        {**item, "expected_revision": updated_revision},
                    )
                    if result["session_id"] != sid:
                        raise ValueError("补齐链质心时收到不同的输入会话。")
                    updated_revision = result["structure"]["revision"]
            except Exception as caught:
                error = caught
            try:
                latest = api.view(sid)
            except Exception:
                if error is not None:
                    raise error
                raise
            if error is None and latest["revision"] != updated_revision:
                error = ValueError("补齐链质心期间输入已改变，请检查最新修订后再生成。")
            return latest, error

        def filled(result):
            if self.current != sid:
                return
            latest, error = result
            self._activate_view(latest, operation="centroids", endpoint_url=ep_url)
            if error is not None:
                self._error(error)
                return
            if _centroid_defaults(latest["structure"]):
                raise ValueError("服务端仍有未设置的链质心，请检查当前输入。")
            self._submit_generation(
                sid,
                latest["revision"],
                options,
                targets,
                "已补齐链 %s 的当前质心，正在并发提交…" % chains,
            )

        self.request(fill, filled, "正在用当前质心补齐链 %s…" % chains, domain="submit")

    def _submit_generation(self, sid, revision, options, targets, message="正在并行分片提交…"):
        try:
            session_api = self._api_for_session(sid)
        except Exception as error:
            self._error(error)
            return
        session_ep_url = _norm_url(session_api.base_url)
        record = self.sessions[sid]
        lineage = record.get("lineage") or {}
        round_num = int(lineage.get("round", 1))
        jm_owner = self.job_manager
        cs_owner = self.cache_store
        tl_owner = self.timeline
        pool_owner = self.pool

        batch = jm_owner.create_batch(
            input_session_id=sid,
            input_label=record["label"],
            input_revision=revision,
            round_number=round_num,
            options=options,
            targets=targets,
            max_per_shard=8,
            input_endpoint_url=session_ep_url,
        )

        # Strict precondition: persist ALL (endpoint, job_id) shards to manifest BEFORE launching any POST!
        try:
            self._save_persisted_workspace(
                job_manager=jm_owner,
                cache_store=cs_owner,
                timeline=tl_owner,
                strict=True,
            )
        except Exception as persist_err:
            jm_owner.batches.pop(batch.batch_id, None)
            self._error(ApiError(f"提交前写入批次清单失败，已中止提交（未发送网络请求）：{persist_err}"))
            return

        if batch.shards:
            first_job_id = batch.shards[0].job_id
            self.job_id.setText(first_job_id)
            if self.api is not None:
                self.settings.setValue("job:" + self.api.base_url, first_job_id)
                self.settings.sync()

        self._rebuild_result_tree(select_batch_id=batch.batch_id)

        has_secondary = any(_norm_url(s.endpoint_url) != session_ep_url for s in batch.shards)

        def api_resolver(ep_url: str) -> Optional[ApiClient]:
            norm = _norm_url(ep_url)
            # Only return an open, connected client from the owning pool generation!
            ep = pool_owner.get_api(norm)
            if ep is not None and not getattr(ep, "closed", False):
                return ep
            return None

        def submit_work():
            # Verify owning client is still open & active before any network request
            cur_session_api = api_resolver(session_ep_url)
            if cur_session_api is None:
                raise ApiError(f"输入节点 {session_ep_url} 连接已关闭或切换，已中止提交。")
            # Pin & verify exact (endpoint, sid, revision) CIF snapshot BEFORE sending any shard!
            view_before = cur_session_api.view(sid)
            if int(view_before.get("revision", -1)) != int(revision):
                raise ApiError(
                    f"输入已变更为 r{view_before.get('revision')}（预期 r{revision}），已中止提交以防混入旧版本。"
                )
            cif_snapshot = cur_session_api.cif(sid)
            view_after = cur_session_api.view(sid)
            if int(view_after.get("revision", -1)) != int(revision):
                raise ApiError(
                    f"提取注释 CIF 期间输入已变更为 r{view_after.get('revision')}，已中止提交以防副节点版本不一致。"
                )
            if has_secondary and (not isinstance(cif_snapshot, str) or not cif_snapshot.strip()):
                raise ApiError("无法获取已校验的完整注释 CIF 快照，已阻止提交副节点分片。")
            if cs_owner is not None and cif_snapshot:
                try:
                    cs_owner.save_reference_cif(batch.batch_id, cif_snapshot)
                except Exception:
                    pass
            def persist_shard_events(shard_events: list[dict]):
                # Persist each shard's CIFs strictly BEFORE writing manifest so complete never outruns CIFs!
                self._persist_events_to_cache(shard_events, cs_owner, strict=True)
                self._save_persisted_workspace(
                    job_manager=jm_owner,
                    cache_store=cs_owner,
                    timeline=tl_owner,
                    strict=(cs_owner is not None),
                )

            try:
                events = jm_owner.submit_batch_sync(
                    batch,
                    api_resolver=api_resolver,
                    input_cif_snapshot=cif_snapshot,
                    expected_view=view_after,
                    primary_endpoint_url=session_ep_url,
                    on_shard_events=persist_shard_events,
                )
            except TypeError:
                events = jm_owner.submit_batch_sync(
                    batch,
                    api_resolver=api_resolver,
                    input_cif_snapshot=cif_snapshot,
                    primary_endpoint_url=session_ep_url,
                )
                persist_shard_events(events)
            return events, cif_snapshot

        def submitted(result_pair):
            events, cif_snapshot = result_pair
            if cif_snapshot:
                self._batch_ref_cifs[batch.batch_id] = cif_snapshot
            persist_errs = self._process_shard_events(events, cache_store=cs_owner)
            self._rebuild_result_tree(select_batch_id=batch.batch_id)
            if not persist_errs and not any(ev.get("type") == "persist_error" for ev in events):
                self._save_persisted_workspace(job_manager=jm_owner, cache_store=cs_owner, timeline=tl_owner)
            if self.auto_seed.isChecked():
                self._bump_seed()
            if self.job_active and not self.timer.isActive():
                self.timer.start()
            shard_events = [e for e in events if e.get("type") != "persist_error"]
            ok_count = sum(1 for e in shard_events if e.get("status") in ("queued", "running", "complete"))
            fail_count = sum(1 for e in shard_events if e.get("status") == "failed")
            if fail_count and not ok_count:
                first_err = next((e.get("error") for e in shard_events if e.get("error")), "提交失败")
                self._error(ApiError(first_err))
            else:
                self.feedback_bar.show_transient(
                    f"已并行提交「{batch.label}」：{ok_count}/{len(shard_events)} 个分片成功"
                    + (f"（{fail_count} 个失败）" if fail_count else "")
                )

        def submit_failed(err):
            for shard in batch.shards:
                if shard.status == "pending" and not shard.submitted_to_server:
                    shard.status = "failed"
                    shard.error = str(err)[:240]
            self._rebuild_result_tree()
            self._save_persisted_workspace(job_manager=jm_owner, cache_store=cs_owner, timeline=tl_owner)
            self._error(err)

        self.request(submit_work, submitted, message, failed=submit_failed, domain="submit")

    def _persist_events_to_cache(
        self,
        events: list[dict],
        cs: Optional[WorkspaceCacheStore],
        *,
        strict: bool = False,
    ) -> list[str]:
        """Persist every valid candidate CIF immediately from worker or UI thread."""
        errors: list[str] = []
        if cs is None:
            return errors
        for ev in events:
            job_id = ev.get("job_id")
            if not job_id:
                continue
            cand_entries = list(ev.get("new_candidates") or []) + list(ev.get("candidates") or [])
            seen_idx: set[int] = set()
            for c in cand_entries:
                try:
                    idx = int(c["candidate_index"])
                except (KeyError, TypeError, ValueError):
                    continue
                if idx in seen_idx:
                    continue
                cif = c.get("cif")
                if isinstance(cif, str) and cif.strip():
                    seen_idx.add(idx)
                    try:
                        cs.save_candidate_cif(job_id, idx, cif)
                    except Exception as exc:
                        if strict:
                            raise
                        errors.append(f"{job_id}[{idx}]: {exc}")
        return errors

    def poll_jobs(self):
        if self._polling or not self.job_active:
            if not self.job_active:
                self.timer.stop()
                self._set_ready()
            return

        jm_owner = self.job_manager
        cs_owner = self.cache_store
        tl_owner = self.timeline
        pool_owner = self.pool

        def api_resolver(ep_url: str) -> Optional[ApiClient]:
            norm = _norm_url(ep_url)
            ep = pool_owner.get_api(norm)
            if ep is not None and not getattr(ep, "closed", False):
                return ep
            return None

        def poll_work():
            def persist_shard_events(shard_events: list[dict]):
                self._persist_events_to_cache(shard_events, cs_owner, strict=True)
                self._save_persisted_workspace(
                    job_manager=jm_owner,
                    cache_store=cs_owner,
                    timeline=tl_owner,
                    strict=(cs_owner is not None),
                )

            try:
                events = jm_owner.poll_active_sync(api_resolver, on_shard_events=persist_shard_events)
            except TypeError:
                events = jm_owner.poll_active_sync(api_resolver)
                if events:
                    persist_shard_events(events)
            return events

        def polled(events):
            if jm_owner is not self.job_manager:
                return
            if events:
                persist_errs = self._process_shard_events(events, cache_store=cs_owner)
                self._rebuild_result_tree()
                if not persist_errs and not any(ev.get("type") == "persist_error" for ev in events):
                    self._save_persisted_workspace(job_manager=jm_owner, cache_store=cs_owner, timeline=tl_owner)
            if not self.job_active:
                self.timer.stop()
            self._set_ready()

        self.request(
            poll_work,
            polled,
            failed=lambda _e: self._set_ready(),
            background=True,
            domain="poll",
        )

    def _process_shard_events(self, events: list[dict], *, cache_store: Optional[WorkspaceCacheStore] = None) -> list[str]:
        cs = cache_store if cache_store is not None else self.cache_store
        new_designs_total = 0
        all_warnings = []
        offline_errors = []
        persist_errors = []
        for ev in events:
            if ev.get("warnings"):
                all_warnings.extend(ev["warnings"])
            ev_type = ev.get("type")
            if ev_type == "persist_error":
                persist_errors.append(str(ev.get("error") or "候选结构缓存写入失败"))
                continue
            cand_entries = list(ev.get("new_candidates") or [])
            if ev_type == "shard_complete":
                cand_entries.extend(ev.get("candidates") or [])
            if cand_entries:
                job_id = ev["job_id"]
                existing = list(self.batches.get(job_id) or [])
                max_idx = max(
                    [len(existing) - 1] + [int(c["candidate_index"]) for c in cand_entries if "candidate_index" in c],
                    default=-1,
                )
                slot_list: list[Optional[str]] = existing + [None] * max(0, max_idx + 1 - len(existing))
                seen_idx: set[int] = set()
                for c in cand_entries:
                    idx = int(c["candidate_index"])
                    if idx in seen_idx:
                        continue
                    cif = c.get("cif")
                    if isinstance(cif, str) and cif.strip():
                        seen_idx.add(idx)
                        if slot_list[idx] is None:
                            new_designs_total += 1
                        slot_list[idx] = cif
                        if cs is not None:
                            try:
                                cs.save_candidate_cif(job_id, idx, cif)
                            except Exception as exc:
                                persist_errors.append(f"{job_id}[{idx}]: {exc}")
                if any(slot is not None for slot in slot_list):
                    self.batches[job_id] = slot_list
            if ev_type == "shard_failed" and ev.get("error"):
                self._set_report(f"[{ev.get('backend_id')}] {ev['error']}", 1, error=True)
            elif ev.get("error") and (
                ev_type in ("shard_offline", "shard_error")
                or ev.get("offline")
                or ev.get("transient")
            ):
                offline_errors.append(f"[{ev.get('endpoint_url') or ev.get('backend_id')}] {ev['error']}")

        if persist_errors:
            safe_errs = [redact_secrets(e, extra_tokens=self._collect_known_tokens()) for e in persist_errors]
            msg = "候选结构或清单写入本地缓存失败（将自动重试）：" + "；".join(safe_errs[:2])
            self.error_banner.show_message(msg)
            self._set_report("\n".join(safe_errs), len(safe_errs), error=True)
        elif offline_errors:
            msg = "部分活跃分片所属节点离线，无法轮询或补取：" + "；".join(offline_errors[:2])
            self.error_banner.show_message(msg)
            self._set_report("\n".join(offline_errors), len(offline_errors), error=True)
        elif all_warnings:
            self._set_report("\n".join(str(w) for w in all_warnings), len(all_warnings))
        if new_designs_total > 0:
            self.feedback_bar.show_transient(
                f"收到 {new_designs_total} 个新设计（点击或按 ↑/↓ 秒速本地预览）"
            )
        return persist_errors

    def recover_job(self):
        job = self.job_id.text().strip()
        if len(job) != 32 or any(c not in "0123456789abcdef" for c in job):
            self._error(ValueError("请输入完整的 32 位任务 ID。"))
            return

        known_ep = ""
        for b in self.job_manager.batches.values():
            for s in b.shards:
                if s.job_id == job:
                    known_ep = s.endpoint_url
                    break
            if known_ep:
                break

        target_ep = known_ep
        if not target_ep:
            chosen_ep = self.recover_endpoint.currentData() if self.recover_endpoint.count() > 0 else ""
            if chosen_ep:
                target_ep = str(chosen_ep)
            else:
                connected_eps = [
                    st.config.url
                    for st in self.pool.states()
                    if st.connected and st.config.enabled and st.api is not None and not getattr(st.api, "closed", False)
                ]
                target_ep = connected_eps[0] if connected_eps else (self.api.base_url if self.api else "")

        try:
            api = self._api_for_endpoint(target_ep)
        except Exception as error:
            self._error(error)
            return

        jm_owner = self.job_manager
        cs_owner = self.cache_store
        tl_owner = self.timeline

        def recover_work():
            pair = jm_owner.recover_job_sync(api, job)
            batch, _shard = pair
            if cs_owner is not None:
                for shard in batch.shards:
                    for idx, cif in enumerate(shard.designs):
                        if isinstance(cif, str) and cif.strip():
                            try:
                                cs_owner.save_candidate_cif(shard.job_id, idx, cif)
                            except Exception:
                                pass
            self._save_persisted_workspace(job_manager=jm_owner, cache_store=cs_owner, timeline=tl_owner)
            return pair

        def recovered(pair):
            if jm_owner is not self.job_manager:
                return
            batch, _shard = pair
            for shard in batch.shards:
                if shard.designs:
                    self.batches[shard.job_id] = list(shard.designs)
            self._rebuild_result_tree(select_batch_id=batch.batch_id)
            self._save_persisted_workspace(job_manager=jm_owner, cache_store=cs_owner, timeline=tl_owner)
            if self.job_active and not self.timer.isActive():
                self.timer.start()
            self.feedback_bar.show_transient(f"已找回任务 {job[:8]}（{_STATUS_TEXT.get(batch.status, batch.status)}）")

        self.request(
            recover_work,
            recovered,
            "正在查询原任务（不会重新提交）…",
            domain="recover",
        )

    def cancel_all_jobs(self):
        active_ids = [b.batch_id for b in self.job_manager.batches.values() if b.is_active]
        if not active_ids:
            return
        jm_owner = self.job_manager
        cs_owner = self.cache_store
        tl_owner = self.timeline
        pool_owner = self.pool

        def strict_resolver(ep_url: str) -> Optional[ApiClient]:
            norm = _norm_url(ep_url)
            ep = pool_owner.get_api(norm)
            if ep is not None and not getattr(ep, "closed", False):
                return ep
            return None

        def cancel_work():
            out = []
            for bid in active_ids:
                out.extend(jm_owner.cancel_batch_sync(bid, strict_resolver))
            self._save_persisted_workspace(job_manager=jm_owner, cache_store=cs_owner, timeline=tl_owner)
            return out

        def done(events):
            if jm_owner is not self.job_manager:
                return
            self._process_shard_events(events, cache_store=cs_owner)
            self._rebuild_result_tree()
            self._save_persisted_workspace(job_manager=jm_owner, cache_store=cs_owner, timeline=tl_owner)
            errs = [e.get("error") for e in events if e.get("error")]
            all_confirmed = bool(events) and all(bool(e.get("confirmed", e.get("status") == "cancelled")) for e in events)
            if errs:
                self._error(ApiError("部分分片取消未确认：" + "；".join(errs[:2])))
            elif all_confirmed:
                self.feedback_bar.show_transient("已确认取消全部运行中的任务。")
            else:
                self.feedback_bar.show_transient("已请求取消全部任务，等待远端确认…")

        self.request(cancel_work, done, "正在取消任务…", domain="cancel")

    def cancel_selected_batch(self):
        batch = self._selected_batch()
        if batch is None or not batch.is_active:
            self.feedback_bar.show_transient("所选批次没有运行中的分片。")
            return
        jm_owner = self.job_manager
        cs_owner = self.cache_store
        tl_owner = self.timeline
        pool_owner = self.pool

        def strict_resolver(ep_url: str) -> Optional[ApiClient]:
            norm = _norm_url(ep_url)
            ep = pool_owner.get_api(norm)
            if ep is not None and not getattr(ep, "closed", False):
                return ep
            return None

        def cancel_work():
            events = jm_owner.cancel_batch_sync(batch.batch_id, strict_resolver)
            self._save_persisted_workspace(job_manager=jm_owner, cache_store=cs_owner, timeline=tl_owner)
            return events

        def done(events):
            if jm_owner is not self.job_manager:
                return
            self._process_shard_events(events, cache_store=cs_owner)
            self._rebuild_result_tree()
            self._save_persisted_workspace(job_manager=jm_owner, cache_store=cs_owner, timeline=tl_owner)
            errs = [e.get("error") for e in events if e.get("error")]
            all_confirmed = bool(events) and all(bool(e.get("confirmed", e.get("status") == "cancelled")) for e in events)
            if errs:
                self._error(ApiError("取消未确认：" + "；".join(errs[:2])))
            elif all_confirmed:
                self.feedback_bar.show_transient(f"已确认取消「{batch.label}」。")
            else:
                self.feedback_bar.show_transient(f"已请求取消「{batch.label}」，等待服务端确认…")

        self.request(
            cancel_work,
            done,
            f"正在取消「{batch.label}」…",
            domain="cancel",
        )

    # ------------------------------------------------------------------ Versioned Batch Tree & Fast Result Preview

    def _rebuild_result_tree(self, select_batch_id: Optional[str] = None):
        tree = self.result_tree
        prev_item = tree.currentItem()
        prev_key = None
        if prev_item is not None:
            data = prev_item.data(0, QtCore.Qt.UserRole)
            if isinstance(data, dict):
                prev_key = (data.get("kind"), data.get("batch_id"), data.get("job_id"), data.get("candidate_index"))

        expanded_batches = set()
        for i in range(tree.topLevelItemCount()):
            top = tree.topLevelItem(i)
            meta = top.data(0, QtCore.Qt.UserRole) or {}
            if top.isExpanded():
                expanded_batches.add(meta.get("batch_id"))

        batches_list = list(reversed(list(self.job_manager.batches.values())))
        restore_target = None

        with QtCore.QSignalBlocker(tree):
            tree.clear()
            for batch in batches_list:
                status_text = _STATUS_TEXT.get(batch.status, batch.status)
                ts = _fmt_clock(batch.created_at)
                title = f"{batch.label} · {batch.input_label or '输入'} (r{batch.input_revision})"
                seed_val = batch.options.get("seed", "-")
                meta_text = f"{batch.completed_samples}/{batch.total_samples} · {batch.backends_summary()} · s={seed_val} · {status_text} {ts}"
                b_item = QtWidgets.QTreeWidgetItem([title, meta_text])
                b_item.setData(0, QtCore.Qt.UserRole, {"kind": "batch", "batch_id": batch.batch_id})
                b_tip = (
                    f"{title}\n后端：{batch.backends_summary()}\n指纹：{batch.fingerprint}\n状态：{status_text}"
                )
                b_item.setToolTip(0, b_tip)
                b_item.setToolTip(1, b_tip)
                tree.addTopLevelItem(b_item)

                if select_batch_id == batch.batch_id:
                    restore_target = b_item
                if prev_key == ("batch", batch.batch_id, None, None):
                    restore_target = b_item

                for cand in batch.all_candidates():
                    cmeta = (
                        self.cache_store.get_candidate_meta(cand["job_id"], cand["candidate_index"])
                        if self.cache_store
                        else {}
                    )
                    star_prefix = "★ " if cmeta.get("starred") else ""
                    missing_suffix = "（待补取）" if cand.get("missing") else ""
                    display_num = int(cand.get("display_index") or cand.get("global_index") or (int(cand["candidate_index"]) + 1))
                    c_label = f"{star_prefix}设计 {display_num}{missing_suffix}"
                    c_info = f"{cand['backend_id']} · seed={cand['seed']}"
                    if cmeta.get("tag"):
                        c_info += f" · {cmeta['tag']}"
                    c_item = QtWidgets.QTreeWidgetItem([c_label, c_info])
                    rec = dict(cand)
                    rec["kind"] = "candidate"
                    rec["batch_id"] = batch.batch_id
                    rec["display_index"] = display_num
                    rec["label"] = f"{batch.label} · 设计 {display_num}"
                    c_item.setData(0, QtCore.Qt.UserRole, rec)
                    c_tip = (
                        f"{rec['label']}\n任务：{cand['job_id']} (idx={cand['candidate_index']})\n"
                        f"后端：{cand['backend_id']} · Seed：{cand['seed']}"
                    )
                    c_item.setToolTip(0, c_tip)
                    c_item.setToolTip(1, c_tip)
                    b_item.addChild(c_item)
                    if prev_key == ("candidate", batch.batch_id, cand["job_id"], cand["candidate_index"]):
                        restore_target = c_item

                if batch.batch_id in expanded_batches or select_batch_id == batch.batch_id or batch.batch_id == batches_list[0].batch_id:
                    b_item.setExpanded(True)

            if restore_target is not None:
                tree.setCurrentItem(restore_target)

        self._apply_result_filter()

    def _apply_result_filter(self, *_):
        query = self.result_filter.text().strip().casefold()
        only_star = self.starred_only.isChecked()
        for i in range(self.result_tree.topLevelItemCount()):
            b_item = self.result_tree.topLevelItem(i)
            batch_match = query in (b_item.text(0) + " " + b_item.text(1)).casefold()
            any_child_visible = False
            for j in range(b_item.childCount()):
                c_item = b_item.child(j)
                rec = c_item.data(0, QtCore.Qt.UserRole) or {}
                cmeta = (
                    self.cache_store.get_candidate_meta(rec.get("job_id", ""), rec.get("candidate_index", 0))
                    if self.cache_store
                    else {}
                )
                star_ok = (not only_star) or bool(cmeta.get("starred"))
                text_ok = (not query) or batch_match or (
                    query in (c_item.text(0) + " " + c_item.text(1) + " " + str(cmeta.get("note", ""))).casefold()
                )
                visible = star_ok and text_ok
                c_item.setHidden(not visible)
                if visible:
                    any_child_visible = True
            b_item.setHidden((only_star or bool(query)) and not any_child_visible and not (batch_match and not only_star))

    def _selected_candidate_record(self) -> Optional[dict]:
        item = self.result_tree.currentItem()
        if item is None:
            return None
        data = item.data(0, QtCore.Qt.UserRole)
        if isinstance(data, dict) and data.get("kind") == "candidate":
            return data
        if isinstance(data, dict) and data.get("kind") == "batch" and item.childCount() > 0:
            child_data = item.child(0).data(0, QtCore.Qt.UserRole)
            if isinstance(child_data, dict):
                return child_data
        return None

    def _selected_batch(self) -> Optional[BatchRun]:
        item = self.result_tree.currentItem()
        if item is None:
            return None
        data = item.data(0, QtCore.Qt.UserRole) or {}
        bid = data.get("batch_id")
        return self.job_manager.batches.get(bid) if bid else None

    def _resolve_candidate_cif(self, record: dict) -> Optional[str]:
        cif = record.get("cif")
        if isinstance(cif, str) and cif.strip():
            return cif
        if self.cache_store is not None:
            cached = self.cache_store.load_candidate_cif(record["job_id"], record["candidate_index"])
            if cached:
                record["cif"] = cached
                return cached
        return None

    def _find_candidate_tree_item(self, key: Optional[tuple[str, str, int]]):
        if key is None:
            return None
        bid, jid, cidx = key
        for i in range(self.result_tree.topLevelItemCount()):
            b_item = self.result_tree.topLevelItem(i)
            for j in range(b_item.childCount()):
                c_item = b_item.child(j)
                rec = c_item.data(0, QtCore.Qt.UserRole)
                if (
                    isinstance(rec, dict)
                    and rec.get("kind") == "candidate"
                    and rec.get("batch_id") == bid
                    and rec.get("job_id") == jid
                    and int(rec.get("candidate_index", -1)) == int(cidx)
                ):
                    return c_item
        return None

    def _restore_result_tree_selection(self, fallback_item=None) -> None:
        target = fallback_item
        if target is None and self._last_loaded_candidate_key is not None:
            target = self._find_candidate_tree_item(self._last_loaded_candidate_key)
        with QtCore.QSignalBlocker(self.result_tree):
            self.result_tree.setCurrentItem(target)

    def _on_result_tree_current_changed(self, item, previous=None):
        """Instant 0-HTTP local preview on click or ↑/↓ keyboard navigation!"""
        if item is None:
            return
        data = item.data(0, QtCore.Qt.UserRole)
        if not isinstance(data, dict) or data.get("kind") != "candidate":
            return
        if not self.open_result(item, fallback_item=previous):
            self._restore_result_tree_selection(fallback_item=previous)

    def open_result(self, item, *, fallback_item=None) -> bool:
        """Load candidate CIF locally in milliseconds — ZERO create_session server round-trip!"""
        if item is None:
            return False
        record = item.data(0, QtCore.Qt.UserRole)
        if not isinstance(record, dict) or record.get("kind") != "candidate":
            return False
        cif = self._resolve_candidate_cif(record)
        if not cif:
            self.feedback_bar.show_transient("该候选设计本地缓存缺失，后台轮询正在从原节点补取…")
            if self.result_tree.currentItem() is item:
                self._restore_result_tree_selection(fallback_item=fallback_item)
            if self.job_active and not self.timer.isActive():
                self.timer.start()
            return False
        key = "cand:%s:%d" % (record["job_id"][:10], record["candidate_index"])
        batch = self.job_manager.batches.get(record.get("batch_id", ""))
        short_name = "b%02d_d%02d" % (
            batch.batch_number if batch else 0,
            record.get("global_index", record["candidate_index"] + 1),
        )
        try:
            # Load and verify local candidate CIF BEFORE hiding/clearing input condition preview!
            self.bridge.load_local_cif(key, cif, label=short_name, group="rfd4_results")
            self._show_candidates({key: record})
            self.feedback_bar.show_transient(f"本地预览：{record['label']}（{record['backend_id']} · seed={record['seed']}）")
            return True
        except Exception as error:
            if self.result_tree.currentItem() is item:
                self._restore_result_tree_selection(fallback_item=fallback_item)
            self._error(error)
            return False

    def highlight_motif_sidechains(self):
        """Show fixed/motif residue side chains as sticks on the active structure (Web Studio feature)."""
        try:
            display_key = self.active_display_key()
            if not display_key or display_key not in self.bridge.objects:
                raise ValueError("请先打开结构或选择一个候选设计。")
            obj = self.bridge.objects[display_key]
            if obj not in cmd.get_names("objects"):
                raise ValueError("当前 PyMOL 对象不存在。")
            motif_indices: set[int] = set()
            for lyr in self.preview_layers:
                if lyr.key in ("coordinate", "sequence", "hotspot"):
                    motif_indices.update(lyr.indices)
            if self.current and self.current in self.sessions and motif_indices:
                view = self.sessions[self.current]["view"]
                atom_ids = view.get("atom_ids") or []
                in_obj = self.bridge.objects.get(self.current)
                res_pairs: set[tuple[str, str]] = set()
                if in_obj and in_obj in cmd.get_names("objects"):
                    id_set = {atom_ids[i] for i in motif_indices if 0 <= i < len(atom_ids)}
                    cmd.iterate(
                        f"model {in_obj}",
                        "out.add((chain, resi)) if int(ID) in ids else None",
                        space={"out": res_pairs, "ids": id_set},
                    )
                if res_pairs:
                    clause = " or ".join(
                        f"(chain {c} and resi {r})" if c else f"(resi {r})"
                        for c, r in sorted(res_pairs)
                    )
                    sel = f"model {obj} and ({clause}) and not (name N+C+O+OXT)"
                    cmd.show("sticks", sel)
                    cmd.util.cnc(sel)
                    self.feedback_bar.show_transient(f"已高亮 {len(res_pairs)} 个 Motif/固定残基侧链")
                    return
            # Fallback: show hetatm & polar sticks if no motif layers recorded
            cmd.show("sticks", f"model {obj} and (hetatm and not solvent)")
            self.feedback_bar.show_transient("当前无 Motif 条件图层，已改为高亮配体侧链（Sticks）")
        except Exception as error:
            self._error(error)

    def open_selected_result(self):
        item = self.result_tree.currentItem()
        if item is not None:
            self.open_result(item)

    def toggle_star_selected(self):
        record = self._selected_candidate_record()
        if not record or self.cache_store is None:
            return
        cur = self.cache_store.get_candidate_meta(record["job_id"], record["candidate_index"])
        new_star = not bool(cur.get("starred"))
        self.cache_store.set_candidate_meta(
            record["job_id"],
            record["candidate_index"],
            starred=new_star,
            extra_tokens=self._collect_known_tokens(),
        )
        self._rebuild_result_tree()
        self.feedback_bar.show_transient("已收藏该设计 ★" if new_star else "已取消收藏")

    def _result_context_menu(self, pos):
        item = self.result_tree.itemAt(pos)
        if item is None:
            return
        self.result_tree.setCurrentItem(item)
        menu = QtWidgets.QMenu(self.result_tree)
        menu.addAction("★ 收藏 / 取消收藏", self.toggle_star_selected)
        menu.addAction("下一轮（分支为新输入）", self.next_round)
        menu.addAction("打开轨迹检查", self.open_trajectory)
        menu.addSeparator()
        menu.addAction("本批全部叠合到原输入快照", self.compare_batch)
        menu.addAction("与原输入快照单独叠合", self.compare_result)
        menu.addAction("同屏显示所选多个设计", self.show_selected_multi)
        menu.addSeparator()
        menu.addAction("导出所选批次 ZIP…", self.export_batch)
        menu.exec_(self.result_tree.viewport().mapToGlobal(pos))

    def _show_candidates(self, records):
        """Switch the scene and editing context together after loading the candidates."""
        with QtCore.QSignalBlocker(self.preview_button):
            self.preview_button.setChecked(False)
        self._set_condition_preview(False)
        self.bridge.activate_many(list(records))
        current = self._selected_candidate_record()
        key = next(iter(records))
        if current:
            selected = "cand:%s:%d" % (current["job_id"][:10], current["candidate_index"])
            if selected in records:
                key = selected
        record = records[key]
        self._active_local_key = key
        self._last_loaded_candidate_key = (
            str(record.get("batch_id", "")),
            str(record["job_id"]),
            int(record["candidate_index"]),
        )
        label = record["label"] if len(records) == 1 else f"{len(records)} 个设计"
        self.readonly_label.setText(f"只读候选预览：{label}（编辑请返回输入）")
        self._set_ready()

    def show_selected_multi(self):
        records = {}
        enabled = set(cmd.get_names("objects", enabled_only=1))
        previous = [key for key, obj in self.bridge.objects.items() if obj in enabled]
        for item in self.result_tree.selectedItems():
            rec = item.data(0, QtCore.Qt.UserRole)
            if not isinstance(rec, dict) or rec.get("kind") != "candidate":
                continue
            cif = self._resolve_candidate_cif(rec)
            if not cif:
                continue
            key = "cand:%s:%d" % (rec["job_id"][:10], rec["candidate_index"])
            try:
                self.bridge.load_local_cif(key, cif, label=f"d{rec.get('global_index', 1)}", group="rfd4_results")
            except Exception as error:
                self.bridge.activate_many(previous)
                self._error(error)
                return
            records[key] = rec
        if not records:
            self._error(ValueError("请先按住 Ctrl/Shift 多选至少两个候选设计。"))
            return
        self._show_candidates(records)
        self.feedback_bar.show_transient(f"已同屏显示 {len(records)} 个候选设计。")

    def _resolve_exact_reference(self, batch: BatchRun) -> tuple[Optional[str], Optional[str]]:
        """Return ``(ref_cif_snapshot, exact_live_sid)`` for exact ``(endpoint, sid, revision)`` alignment."""
        ref_cif = self._batch_ref_cifs.get(batch.batch_id)
        if not ref_cif and self.cache_store is not None:
            ref_cif = self.cache_store.load_reference_cif(batch.batch_id)
            if ref_cif:
                self._batch_ref_cifs[batch.batch_id] = ref_cif
        if ref_cif:
            return ref_cif, None

        target_sid = batch.input_session_id
        batch_ep = _norm_url(getattr(batch, "input_endpoint_url", ""))
        if not batch_ep:
            return None, None
        if target_sid and target_sid in self.sessions and target_sid in self.bridge.objects:
            sess = self.sessions[target_sid]
            sess_rev = int(sess["view"].get("revision", -1))
            sess_ep = _norm_url(sess.get("endpoint_url", ""))
            if sess_ep and batch_ep == sess_ep and sess_rev == int(batch.input_revision):
                try:
                    self.bridge.assert_current(target_sid, allow_rigid_move=True)
                except Exception:
                    return None, None
                return None, target_sid
        return None, None

    def compare_batch(self):
        batch = self._selected_batch()
        if batch is None:
            self._error(ValueError("请先在结果树中选择一个批次。"))
            return
        ref_cif, exact_sid = self._resolve_exact_reference(batch)
        if ref_cif is None and exact_sid is None:
            self._error(
                ValueError(
                    f"找不到「{batch.label}」对应的输入快照（{batch.input_label} r{batch.input_revision}），"
                    "当前输入已编辑或未加载，已阻止错误参考叠合。"
                )
            )
            return

        mobile_keys = []
        for cand in batch.all_candidates():
            cif = self._resolve_candidate_cif(cand)
            if not cif:
                continue
            key = "cand:%s:%d" % (cand["job_id"][:10], cand["candidate_index"])
            short_name = "b%02d_d%02d" % (batch.batch_number, cand["global_index"])
            self.bridge.load_local_cif(key, cif, label=short_name, group="rfd4_results")
            mobile_keys.append(key)
        if not mobile_keys:
            self._error(ValueError("该批次暂无已完成的设计可叠合。"))
            return
        try:
            grp = f"rfd4_cmp_b{batch.batch_number:02d}"
            if ref_cif is not None:
                aligned = self.bridge.align_to_cif_snapshot(
                    mobile_keys,
                    ref_cif,
                    target_label=f"ref_b{batch.batch_number:02d}_r{batch.input_revision}",
                    group_name=grp,
                )
            else:
                aligned = self.bridge.align_batch(mobile_keys, exact_sid, group_name=grp)
            if aligned:
                rmsds = ", ".join(f"{rmsd:.2f}Å" for _, _, rmsd in aligned[:4])
                suffix = "…" if len(aligned) > 4 else ""
                self.feedback_bar.show_transient(f"已叠合 {len(aligned)} 个设计到 r{batch.input_revision} 原快照（RMSD: {rmsds}{suffix}）")
        except Exception as error:
            self._error(error)

    def compare_result(self):
        record = self._selected_candidate_record()
        if not record:
            self._error(ValueError("请先选择一个候选设计。"))
            return
        batch = self.job_manager.batches.get(record.get("batch_id", ""))
        if batch is None:
            self._error(ValueError("找不到该设计所属的批次记录。"))
            return
        ref_cif, exact_sid = self._resolve_exact_reference(batch)
        if ref_cif is None and exact_sid is None:
            self._error(
                ValueError(
                    f"找不到该设计对应修订（r{batch.input_revision}）的原始输入快照，已阻止错误参考叠合。"
                )
            )
            return
        cif = self._resolve_candidate_cif(record)
        if not cif:
            self._error(ValueError("该设计尚未缓存结构 CIF。"))
            return
        key = "cand:%s:%d" % (record["job_id"][:10], record["candidate_index"])
        try:
            self.bridge.load_local_cif(key, cif, label=f"d{record.get('global_index', 1)}", group="rfd4_results")
            if ref_cif is not None:
                aligned = self.bridge.align_to_cif_snapshot(
                    [key],
                    ref_cif,
                    target_label=f"ref_b{batch.batch_number:02d}_r{batch.input_revision}",
                    group_name="rfd4_compare",
                )
            else:
                aligned = self.bridge.align_batch([key], exact_sid, group_name="rfd4_compare")
            if aligned:
                _, copy_name, rmsd = aligned[0]
                self.feedback_bar.show_transient(f"已创建叠合副本 {copy_name} · RMSD {rmsd:.3f} Å")
        except Exception as error:
            self._error(error)

    def next_round(self):
        record = self._selected_candidate_record()
        if not record:
            self._error(ValueError("请先选择作为下一轮起点的 candidate。"))
            return
        if record.get("missing") and not self._resolve_candidate_cif(record):
            self._error(ValueError("所选 candidate 的结构 CIF 尚未就绪或加载失败，无法作为下一轮起点。"))
            return
        ep_url = _norm_url(record.get("endpoint_url", ""))
        try:
            api = self._api_for_endpoint(ep_url)
        except Exception as error:
            self._error(error)
            return
        resolved_ep = _norm_url(api.base_url)
        candidate_index = int(record["candidate_index"])

        def fork():
            result = api.request(
                "POST",
                "/api/pymol/jobs/%s/candidates/%d/fork" % (record["job_id"], candidate_index),
                {},
            )
            return result, api.view(result["session_id"])

        def opened(response):
            result, view = response
            lineage = result.get("lineage", {})
            label = "第%s轮 · 输入" % lineage.get("round", int(record.get("round_number", 1)) + 1)
            self._activate_view(view, label, operation="fork", endpoint_url=resolved_ep)
            self.sessions[view["session_id"]]["lineage"] = lineage
            self.object_combo.setItemData(
                self.object_combo.findData(view["session_id"]),
                "来源：%s\n节点：%s\n任务：%s" % (record["label"], resolved_ep, record["job_id"]),
                QtCore.Qt.ToolTipRole,
            )
            options = result.get("options", {})
            if "thinking" in options:
                self.thinking.setCurrentIndex(max(0, self.thinking.findData(options["thinking"])))
            if "backend" in options:
                self.backend.setCurrentIndex(max(0, self.backend.findData(options["backend"])))
            self.samples.setValue(options.get("samples", self.samples.value()))
            base_seed = options.get("seed", int(self.seed.text() or "42"))
            self.seed.setText(str(suggest_next_seed(base_seed, self.samples.value())))
            if options.get("backbone_k") is not None:
                self.backbone_k.setValue(options["backbone_k"])
            if options.get("latent_k") is not None:
                self.latent_k.setValue(options["latent_k"])
            self.partial.setChecked(options.get("partial_diffusion", False))
            self.partial_percent.setValue(options.get("partial_diffusion_percent", 70))
            stride = options.get("trajectory_stride", 0)
            self.save_trajectory.setChecked(stride > 0)
            self.trajectory_stride.setValue(stride or 10)
            self.tabs.setCurrentIndex(1)
            self.feedback_bar.show_transient(f"已从「{record['label']}」建立独立下一轮输入（归属节点 {resolved_ep}）。")

        self.request(fork, opened, "正在从所选 candidate 建立下一轮输入…", domain="primary")

    def open_trajectory(self):
        record = self._selected_candidate_record()
        if not record:
            self._error(ValueError("请先选择一个 candidate。"))
            return
        ep_url = _norm_url(record.get("endpoint_url", ""))
        try:
            ep_api = self._api_for_endpoint(ep_url)
        except Exception as error:
            self._error(error)
            return

        from .trajectory import TrajectoryDialog

        previous = self._trajectory
        if previous is not None:
            previous.close()
            self._trajectory = None
        dlg = TrajectoryDialog(self, record)
        dlg.api = ep_api
        dlg.destroyed.connect(lambda *_: setattr(self, "_trajectory", None) if self._trajectory is dlg else None)
        self._trajectory = dlg
        dlg.show()
        dlg.load_metadata()

    # ------------------------------------------------------------------ Export & Tools

    def export_current(self):
        if not self.current or self.current not in self.sessions:
            return
        sid = self.current
        try:
            api = self._api_for_session(sid)
        except Exception as error:
            self._error(error)
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "导出带注释 CIF", "design.cif", "CIF (*.cif)")
        if path:
            def saved(cif):
                Path(path).write_text(cif, encoding="utf-8")
                self.feedback_bar.show_transient("已保存带完整注释的 CIF。")

            self.request(lambda: api.cif(sid), saved, "正在导出原始注释…", domain="export")

    def export_batch(self):
        batch = self._selected_batch()
        if batch is None:
            self._error(ValueError("请先在结果树中选择一个批次或设计。"))
            return
        cands = batch.all_candidates()
        if not cands:
            self._error(ValueError("该批次暂无已完成的设计。"))
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "导出本批结果",
            f"rfd4_batch_{batch.batch_number:02d}_r{batch.input_revision}.zip",
            "ZIP (*.zip)",
        )
        if not path:
            return
        try:
            written = 0
            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
                for cand in cands:
                    cif = self._resolve_candidate_cif(cand)
                    if not cif:
                        continue
                    written += 1
                    archive.writestr(
                        f"design-{cand['global_index']:02d}_{cand['backend_id']}_s{cand['seed']}.cif",
                        cif,
                    )
                safe_batch = sanitize_batch_for_export(
                    batch.to_dict(include_cifs=False),
                    extra_tokens=self._collect_known_tokens(),
                )
                archive.writestr(
                    "provenance.json",
                    json.dumps(safe_batch, ensure_ascii=False, indent=2),
                )
            self.feedback_bar.show_transient(f"已导出 {written} 个带注释设计及版本溯源 provenance.json。")
        except Exception as error:
            self._error(error)

    def open_tools(self):
        from .tools import ViewTools

        if self._tools is None:
            self._tools = ViewTools(self)
        self._tools.show()
        self._tools.raise_()

    def _cleanup_bridge_objects(self):
        if hasattr(self.bridge, "cleanup_all"):
            try:
                self.bridge.cleanup_all()
                return
            except Exception:
                pass
        for key in list(self.bridge.objects):
            try:
                self.bridge.drop_object(key)
            except Exception:
                pass

    def cleanup_for_close(self):
        """Idempotent full lifecycle cleanup invoked by both QDockWidget.closeEvent and closeEvent."""
        if self._closed:
            return
        self._closed = True
        self._connection_gen += 1
        self.timer.stop()
        self.selection_timer.stop()
        self._reset_contig()
        pending = list(self._callbacks.values())
        self._callbacks.clear()
        for entry in pending:
            on_discard = entry[7]
            if on_discard is not None:
                try:
                    on_discard()
                except Exception:
                    pass
        try:
            self.preview.clear(restore_default_style=True)
        except Exception:
            pass
        with QtCore.QSignalBlocker(self.preview_button):
            self.preview_button.setChecked(False)
        self.preview_pane.hide()
        self.preview_button.setText("条件图层")
        self.preview.enabled = False
        self._cleanup_bridge_objects()
        if self._tools is not None:
            try:
                self._tools.undo()
            except Exception:
                pass
        for dlg in (self._trajectory, self._revision_dialog, self._tools):
            if dlg is not None:
                try:
                    dlg.close()
                except Exception:
                    pass
        self._trajectory = None
        self._revision_dialog = None
        self._tools = None
        pool_urls = [st.config.url for st in self.pool.states()]
        if self.api is not None:
            pool_urls.append(_norm_url(self.api.base_url))
            try:
                self.api.close()
            except Exception:
                pass
            self.api = None
        try:
            self.pool.close_all()
        except Exception:
            pass
        if self._custom_token_saver is None:
            self._purge_legacy_credentials(pool_urls)
        self.current = None
        self._active_local_key = None
        self._last_loaded_candidate_key = None
        self._workspace_endpoint_url = ""
        self.cache_store = None
        self.sessions.clear()
        self._batch_ref_cifs.clear()
        self.batches.clear()
        self.job_manager = JobManager()
        self.timeline = RevisionTimeline()
        self.object_combo.clear()
        self.result_tree.clear()
        self._chips_initialized = False
        self._set_ready()

    def reopen_after_close(self):
        """Restore clean active lifecycle when the dock widget is re-opened after being closed."""
        if not self._closed:
            return
        self._closed = False
        self._busy_domains.clear()
        self._polling = False
        self.pool = EndpointPool()
        self.bridge = DisplayBridge()
        self.preview = ConditionPreview(self.bridge)
        self._set_ready()
        if (
            self._auto_connect_enabled
            and self.api is None
            and self.settings.value("auto_connect", True, type=bool)
        ):
            QtCore.QTimer.singleShot(0, self._restore_connection)

    def closeEvent(self, event):
        self.cleanup_for_close()
        super().closeEvent(event)
