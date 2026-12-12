"""Variable-topology trajectory viewing and evidence-backed condition tables."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import math
from pathlib import Path
import queue
import threading
import uuid

from pymol import cmd
from pymol.Qt import QtCore, QtGui, QtWidgets

from pymolplugins.core.pymol_display import display_updates
from pymolplugins.ui.tokens import LIGHT_THEME, get_theme

from .bridge import DisplayBridge
from .ui import CompactLabel, button, menu_button, primary

Signal = getattr(QtCore, "Signal", None) or QtCore.pyqtSignal

_DEFAULT_VIEW_CACHE = 64
_EVAL_WORKERS = 3
_PRELOAD_WORKERS = 3

STATUS = {"satisfied": "满足", "unsatisfied": "未满足", "unknown": "无法判断", "unsupported": "不支持"}
COLORS = {
    "satisfied": LIGHT_THEME.status_good_bg,
    "unsatisfied": LIGHT_THEME.status_bad_bg,
    "unknown": LIGHT_THEME.status_warn_bg,
    "unsupported": LIGHT_THEME.status_neutral_bg,
}


def _status_tone_pair(status_key):
    theme = get_theme()
    return {
        "satisfied": (theme.status_good_bg, theme.status_good_fg),
        "unsatisfied": (theme.status_bad_bg, theme.status_bad_fg),
        "unknown": (theme.status_warn_bg, theme.status_warn_fg),
        "unsupported": (theme.status_neutral_bg, theme.status_neutral_fg),
    }.get(status_key, (theme.surface_canvas, theme.text_primary))


CONDITIONS = {"hbond": "氢键", "hydrophobic": "疏水", "pistack": "π 堆积",
              "pication": "π 阳离子", "saltbridge": "盐桥", "metal-coord": "金属配位"}
ROLES = {"DONOR": "供体", "ACCEPTOR": "受体", "BOTH": "供体与受体"}
REASONS = {
    "correct_role_pair_detected": "检测到符合目标角色的配对",
    "no_correct_role_pair_in_complete_qualified_search_scope": "在完整、可判断的范围内未检测到配对",
    "frame_atom_missing": "此帧缺少目标原子",
    "frame_atom_identity_not_unique": "目标原子对应关系不唯一",
    "residue_or_element_changed": "此帧残基或元素改变，不能代替原目标",
    "frame_target_coordinates_nonfinite": "目标原子坐标缺失",
    "missing_required_heavy_atoms": "搜索范围缺少必要重原子",
    "nonstandard_chemistry_in_search_scope": "非标准化学环境不足以支持否定判断",
    "hydrogen_placement_incomplete_or_skipped": "氢原子放置不完整",
    "donor_hydrogen_not_established_at_target": "目标供体未建立可靠的氢原子",
    "unindexed_target_has_no_native_per_step_correspondence": "未索引目标缺少原生逐帧对应关系",
    "condition_or_requested_role_has_no_implemented_local_evaluator": "此条件或角色尚无局部评估方法",
    "hbond_BOTH_is_not_supported_by_the_current_model": "当前模型不支持 BOTH 氢键角色",
    "local_required_heavy_atoms_missing": "配对残基缺少必要重原子，检测结果不足以确认氢键",
    "local_hydrogen_placement_incomplete": "配对原子的氢原子放置不完整",
    "local_hbond_chemistry_not_established": "无法确认配对原子的局部化学环境",
}


def condition_label(condition):
    if not isinstance(condition, dict):
        return ""
    name = condition.get("condition") or ""
    role = condition.get("requested_role") or ""
    label = CONDITIONS.get(name, str(name))
    return label + (" · " + ROLES[role] if role in ROLES else "")


def reason_label(reason):
    if not isinstance(reason, str):
        return str(reason or "")
    for key, label in REASONS.items():
        if reason.startswith(key):
            return label
    return reason


def atom_label(atom):
    if not isinstance(atom, dict):
        return str(atom or "")
    chain = atom.get("chain_iid", atom.get("chain", ""))
    residue = atom.get("res_id", atom.get("resi", ""))
    name = atom.get("atom_name", atom.get("name", ""))
    return "%s / %s %s / %s" % (chain, atom.get("res_name", ""), residue, name)


def _is_nonneg_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_finite_number(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _is_valid_evidence_list(evidence):
    if not isinstance(evidence, list):
        return False
    for entry in evidence:
        if not isinstance(entry, dict):
            return False
        if "distance" in entry and not _is_finite_number(entry["distance"]):
            return False
        if "partner_atom" in entry and entry["partner_atom"] is not None:
            if not isinstance(entry["partner_atom"], (dict, str)):
                return False
        if "atom1" in entry and not _is_nonneg_int(entry["atom1"]):
            return False
        if "atom2" in entry and not _is_nonneg_int(entry["atom2"]):
            return False
    return True


def _is_valid_report(report):
    if not isinstance(report, dict):
        return False
    counts = report.get("counts")
    total = report.get("total_conditions")
    if not isinstance(counts, dict) or not _is_nonneg_int(total):
        return False
    if not all(_is_nonneg_int(v) for v in counts.values()):
        return False
    if "passed" in report and not isinstance(report["passed"], bool):
        return False
    if "summary" in report and report["summary"] is not None:
        if not isinstance(report["summary"], (dict, str)):
            return False
    if "pass_rate" in report and report["pass_rate"] is not None:
        if not _is_finite_number(report["pass_rate"]):
            return False
    for dict_field in ("metrics", "scores"):
        if dict_field in report and report[dict_field] is not None:
            if not isinstance(report[dict_field], dict):
                return False
    if "checks" in report:
        checks = report["checks"]
        if isinstance(checks, list):
            if not all(isinstance(item, dict) for item in checks):
                return False
        elif not isinstance(checks, dict):
            return False
    for list_field in ("violations", "constraints"):
        if list_field in report and report[list_field] is not None:
            items = report[list_field]
            if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
                return False
    if "evidence" in report:
        if not _is_valid_evidence_list(report["evidence"]):
            return False
    if "conditions" in report:
        conds = report["conditions"]
        if not isinstance(conds, list):
            return False
        for cond in conds:
            if not isinstance(cond, dict) or not isinstance(cond.get("status"), str):
                return False
            for str_field in ("condition", "requested_role", "reason"):
                if str_field in cond and cond[str_field] is not None and not isinstance(cond[str_field], str):
                    return False
            if "original_atom" in cond and cond["original_atom"] is not None:
                if not isinstance(cond["original_atom"], (dict, str)):
                    return False
            if "frame_atom_index" in cond and cond["frame_atom_index"] is not None:
                if not _is_nonneg_int(cond["frame_atom_index"]):
                    return False
            if "evidence" in cond and not _is_valid_evidence_list(cond["evidence"]):
                return False
    return True


def _coerce_frame_index(raw_key):
    if isinstance(raw_key, bool) or raw_key is None:
        return None
    if isinstance(raw_key, int):
        return raw_key
    if isinstance(raw_key, str):
        text = raw_key.strip()
        if not text:
            return None
        try:
            return int(text)
        except ValueError:
            return None
    return None


_INDEX_KEYS = ("frame_index", "index", "frame")


def _extract_entry_index(item, valid_frame_set):
    """Validate all explicit index keys on a batch entry.

    Returns:
        ``(frame_idx, present, conflict_indices)`` where ``present`` is True if any
        index key exists on ``item`` with a non-None value, ``frame_idx`` is the
        single agreed valid frame index (or ``None`` if invalid/conflicting/out-of-range),
        and ``conflict_indices`` contains all valid frame indices referenced by a
        malformed or conflicting entry so they are marked rejected.
    """
    if not isinstance(item, dict):
        return None, False, set()
    present_vals = [item[key] for key in _INDEX_KEYS if key in item and item[key] is not None]
    if not present_vals:
        return None, False, set()
    coerced = [_coerce_frame_index(val) for val in present_vals]
    referenced_valid = {idx for idx in coerced if idx is not None and idx in valid_frame_set}
    if any(idx is None for idx in coerced) or len(set(coerced)) > 1:
        return None, True, referenced_valid
    agreed = coerced[0]
    if agreed not in valid_frame_set:
        return None, True, set()
    return agreed, True, set()


def _record_indexed_report(frame_idx, report, valid_map, seen_map, invalid_set):
    if frame_idx in invalid_set:
        valid_map.pop(frame_idx, None)
        return
    if frame_idx in seen_map:
        # Reject duplicate conflicting frame_index entries (never silently overwrite).
        if not _is_valid_report(report) or seen_map[frame_idx] != report:
            valid_map.pop(frame_idx, None)
            invalid_set.add(frame_idx)
        return
    seen_map[frame_idx] = report
    if _is_valid_report(report):
        valid_map[frame_idx] = report
    else:
        invalid_set.add(frame_idx)


def _parse_batch_eval_response(response, all_frames):
    """Strictly parse batch evaluation responses into ``(valid_reports, invalid_indices)``.

    Rules:
      - Unindexed lists are accepted ONLY when ``len(entries) == len(all_frames)``.
      - Indexed entries validate ALL present index aliases (``frame_index``, ``index``,
        ``frame``) for agreement, reject conflicting duplicates, and enforce report schema.
    """
    valid_frame_set = set(all_frames)
    valid_map = {}
    seen_map = {}
    invalid_set = set()

    container = None
    if isinstance(response, dict):
        for field in ("frames", "reports", "results"):
            if field in response and response[field] is not None:
                container = response[field]
                break
        if container is None:
            container = response
    elif isinstance(response, list):
        container = response
    else:
        return valid_map, invalid_set

    if isinstance(container, dict):
        for raw_key, raw_val in container.items():
            frame_idx = _coerce_frame_index(raw_key)
            if frame_idx is None or frame_idx not in valid_frame_set:
                continue
            if isinstance(raw_val, dict):
                inner_idx, inner_present, conflicts = _extract_entry_index(raw_val, valid_frame_set)
                if inner_present and (conflicts or inner_idx != frame_idx):
                    for bad_idx in conflicts | {frame_idx} | ({inner_idx} if inner_idx is not None else set()):
                        valid_map.pop(bad_idx, None)
                        invalid_set.add(bad_idx)
                    continue
                report = raw_val.get("report", raw_val)
            else:
                report = raw_val
            _record_indexed_report(frame_idx, report, valid_map, seen_map, invalid_set)
        return valid_map, invalid_set

    if isinstance(container, list):
        has_any_explicit_index = any(
            isinstance(item, dict) and any(k in item and item[k] is not None for k in _INDEX_KEYS)
            for item in container
        )
        if not has_any_explicit_index:
            # NEVER positionally map a partial or mismatched list onto all_frames.
            if len(container) != len(all_frames):
                return valid_map, invalid_set
            for idx, item in enumerate(container):
                frame_idx = all_frames[idx]
                report = item.get("report", item) if isinstance(item, dict) else item
                _record_indexed_report(frame_idx, report, valid_map, seen_map, invalid_set)
            return valid_map, invalid_set

        for item in container:
            if not isinstance(item, dict):
                continue
            frame_idx, present, conflicts = _extract_entry_index(item, valid_frame_set)
            if conflicts:
                for bad_idx in conflicts:
                    valid_map.pop(bad_idx, None)
                    invalid_set.add(bad_idx)
                continue
            if not present or frame_idx is None:
                continue
            report = item.get("report", item)
            _record_indexed_report(frame_idx, report, valid_map, seen_map, invalid_set)
        return valid_map, invalid_set

    return valid_map, invalid_set


def _extract_batch_reports(response, expected_frames):
    """Normalize Protocol-2 ``evaluate_trajectory_all`` responses into ``(frame_index, report)`` pairs."""
    valid_map, _ = _parse_batch_eval_response(response, expected_frames)
    return list(valid_map.items())


class TrajectoryDialog(QtWidgets.QDialog):
    finished = Signal(int, object, object)
    evalFrameDone = Signal(int, object, object)
    _evalFrameInternal = Signal(int, int, object, object, object)
    _evalBatchDone = Signal(int, bool, object)
    _preloadFrameReady = Signal(int, int, object, int, int)
    _preloadFinished = Signal(int, bool, int, int, int)

    def __init__(self, panel, candidate):
        super().__init__(panel)
        self.panel = panel
        self.api = panel.api
        self.candidate = candidate
        self.base = "/api/pymol/jobs/%s/candidates/%d/trajectory" % (
            candidate["job_id"], candidate["candidate_index"])
        self.bridge = DisplayBridge()
        self.metadata = {}
        self.views = OrderedDict()
        self._max_cache_frames = _DEFAULT_VIEW_CACHE
        self.reports = {}
        self.current_report = None
        self.current_view = None
        self.shown_frame = None
        self.desired_frame = -1
        self.loading = False
        self.last_error = None
        self.evaluation_queue = []
        self.closed = False
        self._closed = False
        self._cleaned_up = False
        self._generation = 0
        self._cancel_event = threading.Event()
        self.measurements = []

        # Independent async request state (decoupled from panel._busy)
        self._request_seq = 0
        self._pending_requests = {}
        self._frame_request_seq = 0
        self._in_flight_frames = set()
        self._prefetching = set()
        self._eval_run_id = 0
        self._eval_cancel = threading.Event()
        self._batch_eval_sem = threading.Semaphore(1)
        self._frame_eval_sem = threading.Semaphore(_EVAL_WORKERS)
        self._eval_active = False
        self._eval_total = 0
        self._eval_done_count = 0
        self._eval_needed = []
        self._eval_key_prefix = None
        self._eval_failed_indices = set()
        self._preload_run_id = 0
        self._preload_cancel = threading.Event()
        self._preload_active = False

        self.finished.connect(self._finish_async)
        self._evalFrameInternal.connect(self._on_eval_frame_internal)
        self._evalBatchDone.connect(self._on_eval_batch_done)
        self._preloadFrameReady.connect(self._on_preload_frame_ready)
        self._preloadFinished.connect(self._on_preload_finished)

        active_getter = getattr(panel, "active_display_key", None)
        self._initial_panel_display_key = (
            active_getter() if callable(active_getter) else getattr(panel, "current", None)
        )
        enabled = set(cmd.get_names("objects", enabled_only=1))
        panel_objects = getattr(getattr(panel, "bridge", None), "objects", {}) or {}
        self.visibility = {obj: obj in enabled for obj in panel_objects.values()}
        self._hidden_objects = set()
        self._hidden_by_dialog = self._hidden_objects
        self.play_timer = QtCore.QTimer(self)
        self.play_timer.setInterval(500)
        self.play_timer.timeout.connect(self.advance)
        self.setWindowTitle("轨迹与局部条件 · " + candidate["label"])
        self.resize(760, 560)
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)
        header = QtWidgets.QHBoxLayout()
        self.explanation = CompactLabel("x1 · 保存帧")
        self.explanation.setToolTip(
            "x1 是各步的干净结构预测，不是分子动力学轨迹；每帧可能有不同的序列与原子。\n"
            "最终结果单独展示；帧编号对应原始保存帧。")
        header.addWidget(self.explanation, 1)
        self.preload_button = button("加载全轨迹到本地", self.preload_all_frames, header)
        self.preload_button.setProperty("role", "compact")
        self.preload_button.setToolTip("后台缓存全部帧到本地内存，实现零延迟流畅播放与拖动")
        self.preload_button.setEnabled(False)
        self.settings_button = button("检测设置", lambda: None, header)
        self.settings_button.setCheckable(True)
        self.more_button = menu_button("更多", header)
        self.fit_action = self.more_button.menu().addAction("自动适配视野")
        self.fit_action.setCheckable(True)
        self.fit_action.setChecked(True)
        self.fit_action.setToolTip("切换帧时居中并适配大小；不改变结构坐标")
        self.preload_action = self.more_button.menu().addAction("加载全轨迹到本地", self.preload_all_frames)
        self.export_action = self.more_button.menu().addAction("保存原始轨迹 CIF…", self.export_trajectory)
        root.addLayout(header)
        row = QtWidgets.QHBoxLayout()
        self.play = button("播放", self.toggle_play, row)
        self.slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.slider.setMinimum(0)
        self.slider.valueChanged.connect(self.choose_frame)
        row.addWidget(self.slider, 1)
        self.frame_label = QtWidgets.QLabel("读取中")
        row.addWidget(self.frame_label)
        self.final_button = button("最终结果", lambda: self.slider.setValue(self.slider.maximum()), row)
        root.addLayout(row)
        settings = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(settings)
        self.hbond_mode = QtWidgets.QComboBox()
        self.hbond_mode.addItem("AtomWorks rosetta", "rosetta")
        self.hbond_mode.addItem("AtomWorks plip", "plip")
        self.interchain = QtWidgets.QCheckBox("仅检查链间相互作用")
        self.interchain.setChecked(True)
        self.hbond_mode.currentIndexChanged.connect(self.clear_assessment)
        self.interchain.toggled.connect(self.clear_assessment)
        form.addRow("检测规则", self.hbond_mode)
        form.addRow(self.interchain)
        self.settings_button.setToolTip("完整氢键规则，不按单一距离判断。\n"
                                       "原子身份或化学环境不完整：无法判断；未实现条件：不支持。")
        settings.hide()
        self.settings_button.toggled.connect(settings.setVisible)
        root.addWidget(settings)
        actions = QtWidgets.QHBoxLayout()
        self.condition_selector = QtWidgets.QComboBox()
        self.condition_selector.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.condition_selector.setMinimumContentsLength(12)
        self.condition_selector.setToolTip("待检查的原始目标范围")
        self.condition_selector.currentIndexChanged.connect(self.clear_assessment)
        actions.addWidget(self.condition_selector, 1)
        self.evaluate_button = primary(button("检查当前帧", self.evaluate_current, actions))
        self.evaluate_all_button = button("检查整条", self.evaluate_all, actions)
        self.stop_button = button("停止", self.stop_evaluation, actions)
        self.stop_button.setToolTip("停止后续帧检查，保留已有结果")
        root.addLayout(actions)
        self.summary = CompactLabel("尚未检查")
        self.summary.setToolTip("选择目标范围后检查当前帧或整条轨迹。满足率保留全部原始目标作为分母。")
        root.addWidget(self.summary)
        self.timeline = QtWidgets.QTableWidget(0, 5)
        self.timeline.setHorizontalHeaderLabels(["保存帧", "满足 / 目标", "可判断", "无法判断", "不支持"])
        self.timeline.setToolTip("满足 / 目标：分母包含无法判断与不支持的原始目标。\n点击行切换帧。")
        self.timeline.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.timeline.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.timeline.cellClicked.connect(self.timeline_selected)
        self.timeline.verticalHeader().hide()
        self.timeline.verticalHeader().setMinimumSectionSize(26)
        self.timeline.verticalHeader().setDefaultSectionSize(26)
        self.timeline.verticalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Fixed)
        self.timeline.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.timeline.setFixedHeight(185)
        root.addWidget(self.timeline)
        self.conditions = QtWidgets.QTableWidget(0, 4)
        self.conditions.setHorizontalHeaderLabels(["条件", "目标原子", "状态", "配对 · 距离"])
        self.conditions.setToolTip("点击行定位目标与配对；悬停查看化学判据与完整依据。")
        self.conditions.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.conditions.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.conditions.cellClicked.connect(self.condition_selected)
        self.conditions.horizontalHeader().setStretchLastSection(True)
        self.conditions.verticalHeader().hide()
        self.conditions.setWordWrap(False)
        self.conditions.setAlternatingRowColors(True)
        for col, width in enumerate((105, 175, 80)):
            self.conditions.setColumnWidth(col, width)
        root.addWidget(self.conditions, 1)
        self.status = CompactLabel()
        root.addWidget(self.status)

    def _run_async(self, call, done, failed=None, message=""):
        """Dispatch an independent background request without touching ``panel._busy``."""
        if self.closed or self._closed or self._cleaned_up or self._cancel_event.is_set():
            return 0
        self._request_seq += 1
        req_id = self._request_seq
        gen = self._generation
        self._pending_requests[req_id] = (gen, done, failed)
        if message:
            self.status.setText(message)

        def execute():
            if self._cancel_event.is_set() or self._closed or self.closed or self._cleaned_up or gen != self._generation:
                return
            try:
                result, error = call(), None
            except Exception as caught:
                result, error = None, caught
            if self._cancel_event.is_set() or self._closed or self.closed or self._cleaned_up or gen != self._generation:
                return
            try:
                self.finished.emit(req_id, result, error)
            except RuntimeError:
                pass

        threading.Thread(target=execute, daemon=True, name="rfd4-trajectory").start()
        return req_id

    def _finish_async(self, req_id, result, error):
        entry = self._pending_requests.pop(req_id, None)
        if entry is None or self.closed or self._cleaned_up:
            return
        gen, done, failed = entry
        if gen != self._generation:
            return
        try:
            if error is not None:
                if callable(failed):
                    failed(error)
                else:
                    self._handle_error(error)
            elif callable(done):
                done(result)
        except Exception as caught:
            self._handle_error(caught)

    def _handle_error(self, error):
        self.last_error = error
        self.play_timer.stop()
        self.play.setText("播放")
        self.status.setText(str(error))
        self.status.set_error()

    def _request(self, call, done, message):
        """Backward-compatible helper delegating to independent async worker."""
        if self.closed:
            return False
        self.last_error = None
        req_id = self._run_async(call, done, failed=self._handle_error, message=message)
        return req_id > 0

    def _cache_view(self, frame, view):
        self.views[frame] = view
        self.views.move_to_end(frame)
        while len(self.views) > self._max_cache_frames:
            evicted = None
            for cached_frame in self.views:
                if cached_frame not in (self.shown_frame, self.desired_frame):
                    evicted = cached_frame
                    break
            if evicted is None:
                self.views.popitem(last=False)
            else:
                self.views.pop(evicted, None)

    def load_metadata(self):
        def loaded(result):
            self.metadata = result
            count = result.get("frame_count", 0)
            self.condition_selector.blockSignals(True)
            self.condition_selector.clear()
            conditions = result.get("conditions", [])
            hbonds = [c["condition_id"] for c in conditions if c.get("condition") == "hbond"]
            if hbonds:
                self.condition_selector.addItem("所有氢键目标", hbonds)
            self.condition_selector.addItem("全部原始条件", None)
            for condition in conditions:
                self.condition_selector.addItem(
                    "%s · %s" % (condition_label(condition), atom_label(condition.get("original_atom"))),
                    [condition["condition_id"]])
            self.condition_selector.blockSignals(False)
            self.slider.blockSignals(True)
            self.slider.setMaximum(count)
            self.slider.setValue(0)
            self.slider.blockSignals(False)
            self.play.setEnabled(count > 1)
            self.evaluate_all_button.setEnabled(count > 0)
            self.preload_button.setEnabled(count > 0)
            self.timeline.setRowCount(count + 1)
            for row in range(count + 1):
                self.timeline.setItem(row, 0, QtWidgets.QTableWidgetItem(
                    "最终结果" if row == count else str(row + 1)))
            warnings = result.get("warnings", [])
            if result.get("status") != "available":
                self.explanation.setText("无保存帧 · 仅最终结果")
                self.explanation.setToolTip("此任务未保留轨迹（%s）；仍可检查最终结果。" % result.get("reason", ""))
            elif warnings:
                explanation = self.explanation.toolTip()
                self.explanation.setText("x1 · 保存帧 · %d 项提示" % len(warnings))
                self.explanation.setToolTip(explanation + "\n" + "\n".join(map(str, warnings)))
            self.choose_frame(0)

        self._run_async(
            lambda: self.api.request("GET", self.base),
            loaded,
            failed=self._handle_error,
            message="正在读取真实轨迹与原始条件…",
        )

    def _frame_at(self, slider_value):
        return -1 if slider_value == self.metadata.get("frame_count", 0) else slider_value

    def choose_frame(self, position):
        self.desired_frame = self._frame_at(position)
        self._frame_request_seq += 1
        self._load_desired()

    def _load_desired(self):
        if self.closed or not self.metadata:
            return
        frame = self.desired_frame
        seq = self._frame_request_seq
        if frame in self.views:
            self.loading = False
            self.views.move_to_end(frame)
            self._show(frame, self.views[frame])
            self._preload_next_frame(frame)
            return
        self.loading = True
        self.status.setText("正在读取帧…" if frame >= 0 else "正在读取最终 candidate…")
        if frame in self._in_flight_frames:
            return
        self._in_flight_frames.add(frame)

        def loaded(view):
            self._in_flight_frames.discard(frame)
            self._cache_view(frame, view)
            if self.closed:
                return
            if frame == self.desired_frame and (seq == self._frame_request_seq or self.shown_frame != frame):
                self.loading = False
                self._show(frame, view)
                self._preload_next_frame(frame)
            elif self.desired_frame in self.views and self.shown_frame != self.desired_frame:
                self.loading = False
                self._show(self.desired_frame, self.views[self.desired_frame])
                self._preload_next_frame(self.desired_frame)
            elif not self._in_flight_frames:
                self.loading = False

        def failed(error):
            self._in_flight_frames.discard(frame)
            if frame == self.desired_frame:
                self.loading = False
                self._handle_error(error)

        self._run_async(
            lambda: self.api.request("GET", self.base + "/frames/%d" % frame),
            loaded,
            failed=failed,
        )

    def _preload_next_frame(self, frame=None):
        """Silently prefetch ``frame + 1`` into LRU cache for instant playback/stepping."""
        if self.closed or self._cleaned_up or not self.metadata:
            return
        current = self.shown_frame if frame is None else frame
        if current is None or current < 0:
            return
        count = self.metadata.get("frame_count", 0)
        next_frame = current + 1
        if next_frame >= count:
            return
        if (
            next_frame in self.views
            or next_frame in self._in_flight_frames
            or next_frame in self._prefetching
        ):
            return
        self._prefetching.add(next_frame)
        self._in_flight_frames.add(next_frame)

        def prefetched(view):
            self._prefetching.discard(next_frame)
            self._in_flight_frames.discard(next_frame)
            if self.closed or self._cleaned_up:
                return
            self._cache_view(next_frame, view)
            if next_frame == self.desired_frame and self.shown_frame != next_frame:
                self.loading = False
                self._show(next_frame, view)
                self._preload_next_frame(next_frame)

        def prefetch_failed(_error):
            self._prefetching.discard(next_frame)
            self._in_flight_frames.discard(next_frame)
            if self.closed or self._cleaned_up:
                return
            if next_frame == self.desired_frame and self.shown_frame != next_frame:
                # User/playback is waiting on this frame: recover via foreground load
                # (which either loads cleanly or surfaces the error and pauses playback).
                self._load_desired()

        self._run_async(
            lambda: self.api.request("GET", self.base + "/frames/%d" % next_frame),
            prefetched,
            failed=prefetch_failed,
        )

    def preload_all_frames(self):
        """Cache all trajectory frames locally in background for instant scrubbing/playback."""
        if self.closed or self._closed or self._cleaned_up or not self.metadata or self._preload_active:
            return
        count = self.metadata.get("frame_count", 0)
        all_frames = list(range(count)) + [-1]
        self._max_cache_frames = max(self._max_cache_frames, len(all_frames))
        missing = [f for f in all_frames if f not in self.views]
        total = len(all_frames)
        if not missing:
            self.status.set_error(False)
            self.status.setText("全轨迹已缓存到本地（%d 帧）。" % total)
            return

        self._preload_cancel = threading.Event()
        cancel_event = self._preload_cancel
        self._preload_run_id += 1
        run_id = self._preload_run_id
        gen = self._generation
        self._preload_active = True
        self.preload_button.setEnabled(False)
        already_cached = total - len(missing)
        self.status.setText("正在缓存全轨迹（%d / %d）…" % (already_cached, total))

        def runner():
            work_queue = queue.Queue()
            for frame in missing:
                work_queue.put(frame)
            state_lock = threading.Lock()
            state = {"done": already_cached, "failed": 0, "cancelled": False}
            workers = max(1, min(_PRELOAD_WORKERS, len(missing)))

            def worker():
                while True:
                    if (
                        self._cancel_event.is_set()
                        or cancel_event.is_set()
                        or self._closed
                        or self.closed
                        or self._cleaned_up
                        or gen != self._generation
                    ):
                        with state_lock:
                            state["cancelled"] = True
                        return
                    try:
                        frame = work_queue.get_nowait()
                    except queue.Empty:
                        return
                    try:
                        if (
                            self._cancel_event.is_set()
                            or cancel_event.is_set()
                            or self._closed
                            or self.closed
                            or self._cleaned_up
                            or gen != self._generation
                        ):
                            with state_lock:
                                state["cancelled"] = True
                            return
                        view = self.api.request("GET", self.base + "/frames/%d" % frame)
                        if not isinstance(view, dict) or not view.get("cif"):
                            raise ValueError("帧视图缺少有效结构数据。")
                    except Exception:
                        with state_lock:
                            state["failed"] += 1
                        continue
                    with state_lock:
                        state["done"] += 1
                        done_snapshot = state["done"]
                    if not (
                        self._cancel_event.is_set()
                        or cancel_event.is_set()
                        or self._closed
                        or self.closed
                        or self._cleaned_up
                        or gen != self._generation
                    ):
                        try:
                            self._preloadFrameReady.emit(run_id, frame, view, done_snapshot, total)
                        except RuntimeError:
                            with state_lock:
                                state["cancelled"] = True
                            return

            try:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    worker_futures = [pool.submit(worker) for _ in range(workers)]
                    for fut in worker_futures:
                        fut.result()
            finally:
                was_cancelled = (
                    state["cancelled"]
                    or cancel_event.is_set()
                    or self._cancel_event.is_set()
                    or self._closed
                    or self.closed
                )
                if not self._closed and not self.closed and not self._cleaned_up and gen == self._generation:
                    try:
                        self._preloadFinished.emit(
                            run_id, was_cancelled, state["done"], state["failed"], total
                        )
                    except RuntimeError:
                        pass

        threading.Thread(target=runner, daemon=True, name="rfd4-trajectory-preload").start()

    def _on_preload_frame_ready(self, run_id, frame, view, done_count, total):
        if self.closed or self._closed or self._cleaned_up or run_id != self._preload_run_id:
            return
        self._cache_view(frame, view)
        self.status.setText("正在缓存全轨迹（%d / %d）…" % (done_count, total))
        if frame == self.desired_frame and self.shown_frame != frame:
            self.loading = False
            self._show(frame, view)

    def _on_preload_finished(self, run_id, cancelled, succeeded, failed_count, total):
        if self.closed or self._closed or self._cleaned_up or run_id != self._preload_run_id:
            return
        self._preload_active = False
        self.preload_button.setEnabled(self.metadata.get("frame_count", 0) > 0)
        if cancelled:
            if failed_count > 0:
                self.status.setText("已取消缓存：已缓存 %d/%d 帧（失败 %d 帧）" % (succeeded, total, failed_count))
            else:
                self.status.setText("已取消缓存：已缓存 %d/%d 帧" % (succeeded, total))
            return
        if failed_count > 0 or succeeded < total:
            actual_failed = max(failed_count, total - succeeded)
            self.status.setText("已缓存 %d/%d 帧（失败 %d 帧）" % (succeeded, total, actual_failed))
            self.status.set_error(True)
            return
        self.status.set_error(False)
        self.status.setText("全轨迹已缓存到本地（%d 帧）。" % total)

    def _show(self, frame, view):
        with display_updates(cmd):
            self.clear_measurements()
            obj = self.bridge.load(view)
            existing = set(cmd.get_names("objects"))
            enabled_now = set(cmd.get_names("objects", enabled_only=1))
            panel_objects = getattr(getattr(self.panel, "bridge", None), "objects", {}) or {}
            for name in panel_objects.values():
                if name in existing and name != obj:
                    if name in enabled_now:
                        self._hidden_objects.add(name)
                    cmd.disable(name)
            for name in self.bridge.objects.values():
                if name in existing and name != obj:
                    cmd.disable(name)
            cmd.enable(obj)
            if self.fit_action.isChecked():
                cmd.zoom("model " + obj, animate=0)
        self.shown_frame = frame
        self.current_view = view
        self.frame_label.setText("最终" if frame == -1 else
                                 "%d / %d" % (frame + 1, self.metadata["frame_count"]))
        self.conditions.setRowCount(0)
        self.current_report = None
        key = self._key(frame)
        if key in self.reports:
            cached = self.reports[key]
            if _is_valid_report(cached):
                try:
                    self._show_report(cached)
                except Exception:
                    self.reports.pop(key, None)
                    self.current_report = None
                    self.conditions.setRowCount(0)
                    self.summary.setText("当前帧 · 未检查")
            else:
                self.reports.pop(key, None)
                self.summary.setText("当前帧 · 未检查")
        else:
            self.summary.setText("当前帧 · 未检查")
        if not self._eval_active and not self._preload_active:
            self.status.setText("最终结果" if frame == -1 else "x1 · 保存帧")

    def _key(self, frame):
        selected = self.condition_selector.currentData()
        return (frame, tuple(selected or []), self.hbond_mode.currentData(), self.interchain.isChecked())

    def _key_prefix(self):
        selected = self.condition_selector.currentData()
        return (tuple(selected or []), self.hbond_mode.currentData(), self.interchain.isChecked())

    def toggle_play(self):
        if self.play_timer.isActive():
            self.play_timer.stop()
            self.play.setText("播放")
        else:
            if self.slider.value() >= self.metadata.get("frame_count", 0) - 1:
                self.slider.setValue(0)
            self.play_timer.start()
            self.play.setText("暂停")

    def advance(self):
        if self.closed or self.shown_frame != self.desired_frame:
            return
        if self.slider.value() >= self.metadata.get("frame_count", 0) - 1:
            self.play_timer.stop()
            self.play.setText("播放")
            return
        self.slider.setValue(self.slider.value() + 1)

    def clear_assessment(self, *_):
        self.stop_evaluation()
        self.conditions.setRowCount(0)
        self.current_report = None
        for row in range(self.timeline.rowCount()):
            for col in range(1, 5):
                self.timeline.setItem(row, col, QtWidgets.QTableWidgetItem(""))
        self.summary.setText("范围已改变 · 待检查")

    def evaluate_current(self):
        if self.shown_frame is None or self.closed:
            return
        self._start_evaluation([self.shown_frame], use_batch_endpoint=False)

    def evaluate_all(self):
        if self.closed or self._closed or self._cleaned_up or not self.metadata:
            return
        total = int(self.metadata.get("frame_count", 0))
        all_frames = list(range(total)) + [-1]
        key_prefix = self._key_prefix()
        cached_frames = set()
        for frame in all_frames:
            key = (frame, *key_prefix)
            if key in self.reports and _is_valid_report(self.reports[key]):
                report = self.reports[key]
                try:
                    self._timeline_report(frame, report)
                    if frame == self.shown_frame:
                        self._show_report(report)
                    cached_frames.add(frame)
                except Exception:
                    self.reports.pop(key, None)
                    if self.current_report is report:
                        self.current_report = None
        needed_indices = sorted(
            set(all_frames) - cached_frames,
            key=lambda idx: (idx < 0, idx),
        )
        if not needed_indices:
            self.last_error = None
            self.status.set_error(False)
            self.status.setText("评估完成")
            self.status.setToolTip("无法判断和不支持的目标未从原始目标分母中删除。")
            return
        self._start_evaluation(needed_indices, use_batch_endpoint=True, expected_batch_frames=all_frames)

    def stop_evaluation(self):
        self._eval_cancel.set()
        self._eval_run_id += 1
        was_active = self._eval_active
        self._eval_active = False
        self.evaluation_queue.clear()
        if was_active and not self.closed and not self._closed and not self._cleaned_up:
            self.status.setText("已停止检查，保留已有结果。")

    @staticmethod
    def _acquire_eval_slot(sem, is_stopped):
        """Acquire a concurrency semaphore slot while honoring cancellation promptly."""
        while True:
            if is_stopped():
                return False
            if sem.acquire(timeout=0.05):
                if is_stopped():
                    sem.release()
                    return False
                return True

    def _start_evaluation(self, frames, *, use_batch_endpoint: bool, expected_batch_frames=None):
        self.stop_evaluation()
        if not frames or self.closed or self._closed or self._cleaned_up:
            return
        condition_ids = self.condition_selector.currentData()
        hbond_model = self.hbond_mode.currentData()
        inter_chain_only = self.interchain.isChecked()
        key_prefix = (tuple(condition_ids or []), hbond_model, inter_chain_only)

        total_saved = int(self.metadata.get("frame_count", 0))
        valid_frame_set = set(range(total_saved)) | {-1}
        unique_frames = [
            f for f in dict.fromkeys(frames)
            if not isinstance(f, bool) and isinstance(f, int) and f in valid_frame_set
        ]
        needed_indices = []
        for frame in unique_frames:
            key = (frame, *key_prefix)
            if key in self.reports and _is_valid_report(self.reports[key]):
                report = self.reports[key]
                try:
                    self._timeline_report(frame, report)
                    if frame == self.shown_frame:
                        self._show_report(report)
                except Exception:
                    self.reports.pop(key, None)
                    if self.current_report is report:
                        self.current_report = None
                    needed_indices.append(frame)
            else:
                needed_indices.append(frame)

        if not needed_indices:
            self.last_error = None
            self.status.set_error(False)
            self.status.setText("评估完成")
            self.status.setToolTip("无法判断和不支持的目标未从原始目标分母中删除。")
            return

        self._eval_cancel = threading.Event()
        cancel_event = self._eval_cancel
        self._eval_run_id += 1
        run_id = self._eval_run_id
        gen = self._generation
        self._eval_active = True
        self._eval_total = len(needed_indices)
        self._eval_done_count = 0
        self._eval_needed = list(needed_indices)
        self._eval_key_prefix = key_prefix
        self._eval_failed_indices = set()
        self.evaluation_queue = list(needed_indices)
        self.status.set_error(False)
        self.status.setText(
            "正在批量检查 %d 帧…" % len(needed_indices)
            if len(needed_indices) > 1
            else "正在按原始目标检查%s…"
            % ("最终 candidate" if needed_indices[0] == -1 else "保存帧 %d" % (needed_indices[0] + 1))
        )

        job_id = self.candidate["job_id"]
        candidate_index = self.candidate["candidate_index"]
        base_path = self.base
        api = self.api
        batch_frame_order = list(expected_batch_frames) if expected_batch_frames is not None else list(unique_frames)

        def is_stopped():
            return (
                self._cancel_event.is_set()
                or cancel_event.is_set()
                or self._closed
                or self.closed
                or self._cleaned_up
                or gen != self._generation
            )

        def emit_frame(frame_idx, report, err):
            if self._closed or self.closed or self._cleaned_up or gen != self._generation:
                return
            try:
                self._evalFrameInternal.emit(run_id, frame_idx, key_prefix, report, err)
            except RuntimeError:
                pass

        def runner():
            failed_indices = set()
            failed_lock = threading.Lock()
            try:
                remaining = list(needed_indices)
                needed_set = set(remaining)
                # Try Protocol 2 single-call batch endpoint first (capped to 1 in-flight across rounds)
                if use_batch_endpoint and hasattr(api, "evaluate_trajectory_all"):
                    batch_payload = {
                        "condition_ids": condition_ids,
                        "hbond_model": hbond_model,
                        "inter_chain_only": inter_chain_only,
                    }
                    if not self._acquire_eval_slot(self._batch_eval_sem, is_stopped):
                        return
                    response = None
                    batch_supported = True
                    try:
                        response = api.evaluate_trajectory_all(job_id, candidate_index, batch_payload)
                    except AttributeError:
                        batch_supported = False
                    except Exception as error:
                        if getattr(error, "status", None) not in (404, 405):
                            with failed_lock:
                                failed_indices.update(remaining)
                            if not is_stopped():
                                emit_frame(remaining[0], None, error)
                            return
                        batch_supported = False
                    finally:
                        self._batch_eval_sem.release()

                    if is_stopped():
                        return
                    if batch_supported:
                        valid_map, _invalid_batch = _parse_batch_eval_response(response, batch_frame_order)
                        seen_in_batch = set()
                        for frame_idx, report in valid_map.items():
                            if is_stopped():
                                return
                            if frame_idx not in needed_set or not _is_valid_report(report):
                                continue
                            seen_in_batch.add(frame_idx)
                            emit_frame(frame_idx, report, None)
                        missing = [i for i in remaining if i not in seen_in_batch]
                        if not missing:
                            return
                        remaining = missing

                # Fallback: bounded worker queue (at most _EVAL_WORKERS concurrent HTTP calls across rounds)
                work_queue = queue.Queue()
                for frame_idx in remaining:
                    work_queue.put(frame_idx)
                workers = max(1, min(_EVAL_WORKERS, len(remaining)))

                def worker():
                    while True:
                        if is_stopped():
                            return
                        try:
                            frame_idx = work_queue.get_nowait()
                        except queue.Empty:
                            return
                        payload = {
                            "frame_index": frame_idx,
                            "condition_ids": condition_ids,
                            "hbond_model": hbond_model,
                            "inter_chain_only": inter_chain_only,
                        }
                        if not self._acquire_eval_slot(self._frame_eval_sem, is_stopped):
                            return
                        try:
                            report = api.request("POST", base_path + "/evaluate", payload)
                        except Exception as error:
                            with failed_lock:
                                failed_indices.add(frame_idx)
                            if not is_stopped():
                                emit_frame(frame_idx, None, error)
                            continue
                        finally:
                            self._frame_eval_sem.release()
                        if is_stopped():
                            return
                        if not _is_valid_report(report):
                            with failed_lock:
                                failed_indices.add(frame_idx)
                            emit_frame(
                                frame_idx,
                                None,
                                ValueError("第 %s 帧返回了无效的评估报告。" % frame_idx),
                            )
                            continue
                        emit_frame(frame_idx, report, None)

                with ThreadPoolExecutor(max_workers=workers) as pool:
                    worker_futures = [pool.submit(worker) for _ in range(workers)]
                    for fut in worker_futures:
                        fut.result()
            finally:
                was_cancelled = (
                    cancel_event.is_set()
                    or self._cancel_event.is_set()
                    or self._closed
                    or self.closed
                )
                if not self._closed and not self.closed and not self._cleaned_up and gen == self._generation:
                    try:
                        self._evalBatchDone.emit(run_id, was_cancelled, set(failed_indices))
                    except RuntimeError:
                        pass

        threading.Thread(target=runner, daemon=True, name="rfd4-trajectory-eval").start()

    def _on_eval_frame_internal(self, run_id, frame, key_prefix, report, error):
        if self.closed or self._closed or self._cleaned_up or run_id != self._eval_run_id:
            return
        if error is not None:
            self._eval_failed_indices.add(frame)
            if frame in self.evaluation_queue:
                self.evaluation_queue.remove(frame)
            self.last_error = error
            if self._eval_total <= 1:
                self._eval_active = False
                self.evaluation_queue.clear()
                self._handle_error(error)
            self.evalFrameDone.emit(frame, None, error)
            return
        if not _is_valid_report(report):
            invalid_err = ValueError("第 %s 帧返回了无效的评估报告。" % frame)
            self._eval_failed_indices.add(frame)
            if frame in self.evaluation_queue:
                self.evaluation_queue.remove(frame)
            self.last_error = invalid_err
            if self._eval_total <= 1:
                self._eval_active = False
                self.evaluation_queue.clear()
                self._handle_error(invalid_err)
            self.evalFrameDone.emit(frame, None, invalid_err)
            return
        key = (frame, *key_prefix)
        was_pending = frame in self.evaluation_queue
        if not was_pending and key in self.reports:
            return
        # Render BEFORE caching or counting as succeeded so malformed payloads never pollute cache.
        if key == self._key(frame):
            try:
                self._timeline_report(frame, report)
                if frame == self.shown_frame:
                    self._show_report(report)
            except Exception as render_err:
                self.reports.pop(key, None)
                if self.current_report is report:
                    self.current_report = None
                self._eval_failed_indices.add(frame)
                if frame in self.evaluation_queue:
                    self.evaluation_queue.remove(frame)
                self.last_error = render_err
                if self._eval_total <= 1:
                    self._eval_active = False
                    self.evaluation_queue.clear()
                    self._handle_error(render_err)
                self.evalFrameDone.emit(frame, None, render_err)
                return
        self.reports[key] = report
        self._eval_failed_indices.discard(frame)
        if was_pending:
            self.evaluation_queue.remove(frame)
            self._eval_done_count += 1
        if self._eval_total > 1:
            self.status.setText("已检查 %d / %d 帧…" % (self._eval_done_count, self._eval_total))
        self.evalFrameDone.emit(frame, report, None)

    def _on_eval_batch_done(self, run_id, cancelled, failed_indices):
        if self.closed or self._closed or self._cleaned_up or run_id != self._eval_run_id:
            return
        was_active = self._eval_active
        self._eval_active = False
        self.evaluation_queue.clear()
        if isinstance(failed_indices, (set, list, tuple)):
            self._eval_failed_indices.update(failed_indices)
        if not was_active:
            return
        if cancelled:
            return
        total_needed = len(self._eval_needed)
        key_prefix = self._eval_key_prefix
        cached_ok = sum(
            1
            for f in self._eval_needed
            if key_prefix is not None
            and (f, *key_prefix) in self.reports
            and _is_valid_report(self.reports[(f, *key_prefix)])
        )
        missing_or_failed = total_needed - cached_ok
        if missing_or_failed == 0 and not self._eval_failed_indices:
            self.last_error = None
            self.status.set_error(False)
            self.status.setText("评估完成")
            self.status.setToolTip("无法判断和不支持的目标未从原始目标分母中删除。")
        else:
            bad_count = max(missing_or_failed, len(self._eval_failed_indices))
            self.status.setText(
                "部分完成：已评估 %d/%d 帧（失败/缺失 %d 帧）"
                % (cached_ok, total_needed, bad_count)
            )
            self.status.set_error(True)

    def _timeline_report(self, frame, report):
        row = self.metadata.get("frame_count", 0) if frame == -1 else frame
        if not isinstance(row, int) or row < 0 or row >= self.timeline.rowCount():
            return
        counts = report["counts"]
        total = report["total_conditions"]
        satisfied = counts.get("satisfied", 0)
        values = ["%s / %s" % (satisfied, total), satisfied + counts.get("unsatisfied", 0),
                  counts.get("unknown", 0), counts.get("unsupported", 0)]
        for col, value in enumerate(values, 1):
            item = QtWidgets.QTableWidgetItem(str(value))
            item.setToolTip("原始目标 %s；满足 %s；未满足 %s；无法判断 %s；不支持 %s" % (
                total, satisfied, counts.get("unsatisfied", 0), counts.get("unknown", 0), counts.get("unsupported", 0)))
            if col == 1:
                state = ("satisfied" if total and satisfied == total else
                         "unsatisfied" if counts.get("unsatisfied", 0) else "unknown")
                bg, fg = _status_tone_pair(state)
                item.setBackground(QtGui.QColor(bg))
                item.setForeground(QtGui.QColor(fg))
            self.timeline.setItem(row, col, item)

    def _show_report(self, report):
        self.current_report = report
        counts = report["counts"]
        known = counts.get("satisfied", 0) + counts.get("unsatisfied", 0)
        self.summary.setText("满足 %s / %s · 可判断 %s · 无法判断 %s · 不支持 %s"
                             % (counts.get("satisfied", 0), report["total_conditions"], known,
                                counts.get("unknown", 0), counts.get("unsupported", 0)))
        self.summary.setToolTip(self.summary.text() + "\n分母为原始目标总数，包含无法判断与不支持。")
        rows = report.get("conditions", [])
        self.conditions.setRowCount(len(rows))
        for row, condition in enumerate(rows):
            evidence = condition.get("evidence", [])
            reason = condition.get("reason") or ""
            details = "; ".join(
                    "%s · %.2f Å" % (atom_label(p.get("partner_atom")), p.get("distance", 0))
                    for p in evidence)
            values = [condition_label(condition), atom_label(condition.get("original_atom")),
                      STATUS.get(condition["status"], condition["status"]), details or "—"]
            for col, value in enumerate(values):
                item = QtWidgets.QTableWidgetItem(str(value))
                item.setToolTip("%s\n%s\n%s\n%s" % (
                    value, reason_label(reason), reason, details))
                if col == 2:
                    bg, fg = _status_tone_pair(condition["status"])
                    item.setBackground(QtGui.QColor(bg))
                    item.setForeground(QtGui.QColor(fg))
                self.conditions.setItem(row, col, item)

    def timeline_selected(self, row, column):
        self.slider.setValue(row)

    def clear_measurements(self):
        for name in self.measurements:
            cmd.delete(name)
        self.measurements.clear()

    def condition_selected(self, row, column):
        if self.current_report is None or self.current_view is None:
            return
        condition = self.current_report["conditions"][row]
        indices = []
        if condition.get("frame_atom_index") is not None:
            indices.append(condition["frame_atom_index"])
        for pair in condition.get("evidence", []):
            indices.extend([pair["atom1"], pair["atom2"]])
        if not indices:
            self.status.setText(condition.get("reason", "此目标在当前帧无法定位。"))
            return
        sid = self.current_view["session_id"]
        try:
            atom_ids = self.current_view["atom_ids"]
            if any(isinstance(index, bool) or not isinstance(index, int) or
                   not 0 <= index < len(atom_ids) for index in indices):
                raise ValueError("当前帧的目标或配对原子索引超出范围，请重新检查。")
            self.bridge.select_indices(sid, sorted(set(indices)))
            obj = self.bridge.objects[sid]
            cmd.show("sticks", "byres (%s)" % self.bridge.selection_name)
            self.clear_measurements()
            for pair in condition.get("evidence", []):
                name = "rfd4_hbond_" + uuid.uuid4().hex[:8]
                cmd.distance(name, "(model %s) and id %d" % (obj, atom_ids[pair["atom1"]]),
                             "(model %s) and id %d" % (obj, atom_ids[pair["atom2"]]), mode=0)
                self.measurements.append(name)
        except Exception as error:
            self.status.setText(str(error))
            self.status.set_error()

    def export_trajectory(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "保存原始 x1 轨迹", "trajectory-x1.cif", "CIF (*.cif)")
        if path:
            def saved(cif):
                Path(path).write_text(cif, encoding="utf-8")
                self.status.setText("已保存原始多模型 CIF。")

            def fetch_cif():
                if hasattr(self.api, "trajectory_cif"):
                    return self.api.trajectory_cif(
                        self.candidate["job_id"], self.candidate["candidate_index"]
                    )
                return self.api.request("GET", self.base + "/cif", text=True)

            self._run_async(fetch_cif, saved, failed=self._handle_error, message="正在下载原始轨迹…")

    def _cleanup(self):
        """Idempotently cancel async work, free caches, and clean up PyMOL trajectory objects."""
        if self._cleaned_up:
            return
        self._cleaned_up = True
        self.closed = True
        self._closed = True
        self._generation += 1
        self._cancel_event.set()
        self._eval_cancel.set()
        self._preload_cancel.set()
        self._eval_run_id += 1
        self._preload_run_id += 1
        self._frame_request_seq += 1
        self._eval_active = False
        self._preload_active = False
        self.loading = False
        self._pending_requests.clear()
        self._in_flight_frames.clear()
        self._prefetching.clear()
        self.play_timer.stop()
        self.evaluation_queue.clear()
        self._eval_needed.clear()
        self._eval_failed_indices.clear()
        self.views.clear()
        self.reports.clear()
        self.current_report = None
        self.current_view = None
        try:
            self.clear_measurements()
        except Exception:
            pass
        try:
            self.bridge.cleanup_all()
        except Exception:
            for key in list(self.bridge.objects.keys()):
                try:
                    self.bridge.drop_object(key)
                except Exception:
                    pass
            try:
                cmd.delete(self.bridge.selection_name)
            except Exception:
                pass
        try:
            existing = set(cmd.get_names("objects"))
            for obj in list(self._hidden_objects):
                if obj in existing:
                    try:
                        cmd.enable(obj)
                    except Exception:
                        pass
        except Exception:
            pass
        self._hidden_objects.clear()
        self.visibility.clear()
        self.deleteLater()

    def closeEvent(self, event):
        self._cleanup()
        super().closeEvent(event)

    def done(self, result):
        self._cleanup()
        super().done(result)

    def reject(self):
        self._cleanup()
        super().reject()
