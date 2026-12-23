"""Annotator batch page with main-thread PyMOL execution."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time
import traceback
import uuid

from pymol.Qt import QtCore, QtGui, QtWidgets

from pymolplugins.core.windows_paths import windows_long_path
from pymolplugins.dataset.mapping_store import read_mapping_store_readonly
from pymolplugins.dataset.sources.csv_source import read_csv_header
from pymolplugins.presentation.command_templates import format_commands
from pymolplugins.ui.collapsible import CollapsibleSection
from pymolplugins.ui.icons import set_tool_icon
from pymolplugins.ui.interactions import install_wheel_guard, safe_restore_focus, set_inline_validity
from pymolplugins.ui.panel_style import InlineFeedbackBar
from .batch_plan import id_pattern_glob
from .batch_review import ComparisonReview, prepare_comparison_review, write_comparison_review
from .batch_runner import BatchRunner
from .batch_sources import BatchConfig, BatchItem, BatchPlan, file_stamp, native_path, prepare_batch

_STALE_RETRY_MESSAGE = "Source inputs changed since the last run — click Preview to refresh."


_PRESETS = {
    "Align": "align {A}, {B}",
    "Superpose": "super {A}, {B}",
    "RMSD without fitting": "rms_cur {A}, {B}",
}

_RERUN_HINT = "Run batch disabled (existing outputs) — choose a new output folder and preview to rerun."


def _next_output_folder(path):
    raw = str(path or "").strip()
    if not raw:
        return ""
    current = Path(raw)
    name = current.name
    parent = current.parent
    match = re.match(r"^(.*)_run(\d+)$", name)
    if match:
        stem, number = match.group(1), int(match.group(2)) + 1
    else:
        stem, number = name, 2
    while True:
        candidate = parent / f"{stem}_run{number}"
        if not os.path.lexists(native_path(str(candidate))):
            return str(candidate)
        number += 1


def _format_batch_errors(report):
    errors = [row for row in report.get("results", ()) if row.get("status") == "failed"]
    sections = []
    if report.get("error"):
        sections.append(str(report["error"]))
    if errors:
        noun = "pair" if len(errors) == 1 else "pairs"
        sections.append(f"{len(errors)} {noun} failed")
        for err in errors:
            step = err.get("failed_step") or ""
            msg = err.get("error") or ""
            header = f"ID {err['id']}: {step}" if step else f"ID {err['id']}"
            sections.append(f"{header}\n{msg}" if msg else header)
    return "\n\n".join(sections)


class PairTableModel(QtCore.QAbstractTableModel):
    headers = ("ID", "A", "B", "Status", "Last step", "Error")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = []
        self.review = False

    def rowCount(self, parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=QtCore.Qt.DisplayRole):
        if role == QtCore.Qt.DisplayRole:
            return self.headers[section] if orientation == QtCore.Qt.Horizontal else section + 1

    def data(self, index, role=QtCore.Qt.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        if role == QtCore.Qt.ToolTipRole and index.column() == 4:
            return "\n".join(row.get("commands", row["steps"]))
        if role == QtCore.Qt.ToolTipRole and index.column() in (1, 2):
            return row["A" if index.column() == 1 else "B"] + "\n" + "\n".join(row.get("planned_outputs", []))
        if role == QtCore.Qt.DisplayRole and self.review and index.column() in (1, 2):
            return Path(row["A" if index.column() == 1 else "B"]).name
        if role in (QtCore.Qt.DisplayRole, QtCore.Qt.ToolTipRole):
            values = (row["id"], row["A"], row["B"], row["status"],
                      row.get("failed_step") or (row["steps"][-1] if row["steps"] else ""), row.get("error", ""))
            return str(values[index.column()])
        if role == QtCore.Qt.ForegroundRole and row["status"] == "failed":
            from pymolplugins.ui.tokens import get_theme

            return QtGui.QBrush(QtGui.QColor(get_theme().status_error_fg))

    def set_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def refresh_rows(self, start, end):
        if self.rows:
            self.dataChanged.emit(self.index(max(0, start), 0), self.index(min(end, len(self.rows) - 1), 5))


def _line_with_browse(callback):
    line = QtWidgets.QLineEdit()
    button = QtWidgets.QToolButton()
    set_tool_icon(button, "folder")
    button.setToolTip("Browse")
    button.setAccessibleName("Browse")
    button.setProperty("role", "icon")
    button.setFixedSize(34, 34)
    button.clicked.connect(callback)
    row = QtWidgets.QWidget()
    layout = QtWidgets.QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(line, 1)
    layout.addWidget(button)
    return line, row


def _columns(dialog, form):
    dialog.column_box = QtWidgets.QWidget()
    columns = QtWidgets.QHBoxLayout(dialog.column_box)
    columns.setContentsMargins(0, 0, 0, 0)
    dialog.a_column = QtWidgets.QComboBox()
    dialog.id_column = QtWidgets.QComboBox()
    for title, widget in (("Candidate column", dialog.a_column), ("ID column", dialog.id_column)):
        widget.setAccessibleName(title)
        widget.setEditable(True)
        widget.setMinimumContentsLength(10)
        widget.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        columns.addWidget(QtWidgets.QLabel(title))
        columns.addWidget(widget, 1)
    dialog.headers_button = QtWidgets.QToolButton()
    set_tool_icon(dialog.headers_button, "reload")
    dialog.headers_button.setToolTip("Read CSV columns")
    dialog.headers_button.setAccessibleName("Read CSV columns")
    dialog.headers_button.setProperty("role", "icon")
    dialog.headers_button.setFixedSize(34, 34)
    dialog.headers_button.clicked.connect(dialog.read_headers)
    columns.addWidget(dialog.headers_button)
    form.addRow(dialog.column_box)


def _path_options(dialog, form):
    dialog.location_section = CollapsibleSection("File locations")
    dialog.location_toggle = dialog.location_section.toggle
    dialog.location_box = dialog.location_section.content
    advanced = QtWidgets.QFormLayout(dialog.location_box)
    advanced.setContentsMargins(0, 8, 0, 0)
    advanced.setSpacing(14)
    dialog.profile = QtWidgets.QComboBox()
    dialog.profile.setAccessibleName("Server profile")
    dialog.profile.setEditable(True)
    dialog.profile.addItem("custom")
    for profile in read_mapping_store_readonly()["profiles"]:
        if profile["name"] != "custom":
            dialog.profile.addItem(profile["name"])
    dialog.base = QtWidgets.QLineEdit()
    dialog.base.setAccessibleName("Base folder")
    dialog.target_format = QtWidgets.QComboBox()
    dialog.target_format.setAccessibleName("This computer's path format")
    dialog.target_format.addItems(["custom", "windows", "posix", "wsl"])
    dialog.distribution = QtWidgets.QLineEdit()
    dialog.distribution.setAccessibleName("WSL distribution")
    dialog.encoding = QtWidgets.QLineEdit("utf-8-sig")
    dialog.encoding.setAccessibleName("CSV encoding")
    dialog.delimiter = QtWidgets.QComboBox()
    dialog.delimiter.setAccessibleName("CSV separator")
    dialog.delimiter.addItems(["auto", "comma", "tab", "semicolon", "pipe"])
    for title, widget in (("Server profile", dialog.profile), ("Base folder", dialog.base),
                          ("This computer's format", dialog.target_format),
                          ("WSL distribution", dialog.distribution),
                          ("CSV encoding", dialog.encoding), ("Separator", dialog.delimiter)):
        advanced.addRow(title, widget)
    form.addRow(dialog.location_section)


def _input_page(dialog):
    page = QtWidgets.QWidget()
    form = QtWidgets.QFormLayout(page)
    form.setContentsMargins(0, 14, 8, 8)
    form.setSpacing(14)
    form.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
    dialog.workflow = QtWidgets.QComboBox()
    dialog.workflow.setAccessibleName("Task")
    dialog.workflow.addItem("Process and save structures", "process")
    dialog.workflow.addItem("Review in PyMOL", "review")
    selectors = QtWidgets.QWidget()
    row = QtWidgets.QHBoxLayout(selectors)
    row.setContentsMargins(0, 0, 0, 0)
    dialog.source = QtWidgets.QComboBox()
    dialog.source.setAccessibleName("Input source")
    dialog.source.addItem("Folder / file patterns", "files")
    dialog.source.addItem("CSV table", "csv")
    dialog.mode = QtWidgets.QComboBox()
    dialog.mode.setAccessibleName("Pairing")
    dialog.mode.addItem("All against reference", "reference")
    dialog.mode.addItem("Match files by ID", "paired")
    row.addWidget(dialog.source, 1)
    row.addWidget(dialog.mode, 1)
    form.addRow("Input / pairing", selectors)
    dialog.review_view = QtWidgets.QComboBox()
    dialog.review_view.addItem("Aligned overlay", "overlay")
    dialog.review_view.addItem("Sequence differences", "mutations")
    dialog.review_view.addItem("Optimization path", "lineage")
    dialog.review_view.setItemData(2, "Requires a CSV ordered by round. Place the promoted candidate last in each round.", QtCore.Qt.ToolTipRole)
    task_row = QtWidgets.QWidget()
    tasks = QtWidgets.QHBoxLayout(task_row)
    tasks.setContentsMargins(0, 0, 0, 0)
    tasks.addWidget(dialog.workflow, 1)
    tasks.addWidget(dialog.review_view, 1)
    dialog.review_view.setAccessibleName("Review view")
    form.insertRow(0, "Task", task_row)
    _pattern_options(dialog, form)
    dialog.a_edit, a_row = _line_with_browse(dialog.browse_a)
    dialog.a_label = QtWidgets.QLabel("Candidate files")
    form.addRow(dialog.a_label, a_row)
    _columns(dialog, form)
    dialog.b_edit, dialog.b_file_row = _line_with_browse(dialog.browse_b)
    dialog.b_column = QtWidgets.QComboBox()
    dialog.b_column.setAccessibleName("Reference column")
    dialog.b_column.setEditable(True)
    dialog.b_stack = QtWidgets.QStackedWidget()
    dialog.b_stack.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
    dialog.b_stack.addWidget(dialog.b_file_row)
    dialog.b_stack.addWidget(dialog.b_column)
    dialog.b_label = QtWidgets.QLabel("Reference file")
    form.addRow(dialog.b_label, dialog.b_stack)
    dialog.ids = QtWidgets.QLineEdit()
    dialog.ids.setAccessibleName("Limit to IDs")
    dialog.ids.setPlaceholderText("1-20,25")
    dialog.ids.setToolTip("Empty selects all IDs. Comma-separated IDs and numeric ranges are accepted.")
    form.addRow("Limit to IDs", dialog.ids)
    dialog.output, output_row = _line_with_browse(dialog.browse_output)
    dialog.output_label = QtWidgets.QLabel("Output directory")
    dialog.output_row = output_row
    form.addRow(dialog.output_label, output_row)
    dialog.save_b = QtWidgets.QCheckBox("Also save processed reference")
    dialog.on_error = QtWidgets.QComboBox()
    dialog.on_error.setAccessibleName("On error")
    dialog.on_error.addItem("Stop on error", "stop")
    dialog.on_error.addItem("Continue with next pair", "continue")
    form.addRow(dialog.save_b, dialog.on_error)
    _path_options(dialog, form)
    dialog.command_section = CollapsibleSection("Commands per pair", expanded=False)
    recipe = QtWidgets.QVBoxLayout(dialog.command_section.content)
    recipe.setContentsMargins(0, 0, 0, 0)
    recipe.addWidget(_command_page(dialog))
    form.addRow(dialog.command_section)
    area = QtWidgets.QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QtWidgets.QFrame.NoFrame)
    area.setWidget(page)
    return area


def _pattern_options(dialog, form):
    dialog.match_box = QtWidgets.QWidget()
    layout = QtWidgets.QFormLayout(dialog.match_box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(14)
    dialog.match = QtWidgets.QComboBox()
    dialog.match.setAccessibleName("Filename matching")
    for label, value in (("ID template", "template"), ("Wildcard", "glob"), ("Regular expression", "regex")):
        dialog.match.addItem(label, value)
    dialog.match.setToolTip("Template: {id}. Wildcard: one * captures the ID; {id} also allows other wildcards.")
    layout.addRow("Filename matching", dialog.match)
    dialog.regex_box = QtWidgets.QWidget()
    fields = QtWidgets.QFormLayout(dialog.regex_box)
    fields.setContentsMargins(0, 0, 0, 0)
    fields.setSpacing(14)
    dialog.a_pattern, dialog.b_pattern = QtWidgets.QLineEdit(), QtWidgets.QLineEdit()
    for title, edit in (("A expression", dialog.a_pattern), ("B expression", dialog.b_pattern)):
        edit.setToolTip("Full filename regex, with (?P<id>...) or exactly one capture group. A/B inputs are directories.")
        fields.addRow(title, edit)
    layout.addRow(dialog.regex_box)
    form.addRow(dialog.match_box)


def _command_page(dialog):
    page = QtWidgets.QWidget()
    layout = QtWidgets.QVBoxLayout(page)
    layout.setContentsMargins(0, 14, 0, 0)
    layout.setSpacing(14)
    dialog.preset = QtWidgets.QComboBox()
    dialog.preset.addItems(list(_PRESETS) + ["Custom"])
    dialog.commands = QtWidgets.QPlainTextEdit(_PRESETS["Align"])
    dialog.commands.setTabChangesFocus(True)
    dialog.commands.setObjectName("commandEditor")
    dialog.commands.setToolTip("One PyMOL command per line. Fields: {A}, {B}, {id}, {index}, "
                               "{A_source}, {B_source}, {output_A}, {output_B}, {output_dir}.")
    dialog.commands.setMinimumHeight(100)
    dialog.commands.setMaximumHeight(160)
    layout.addWidget(dialog.preset)
    layout.addWidget(dialog.commands, 1)

    dialog.preset.activated.connect(lambda index: dialog.commands.setPlainText(
        _PRESETS[dialog.preset.itemText(index)]) if dialog.preset.itemText(index) in _PRESETS else None)
    return page


def _footer(dialog, layout):
    dialog.feedback_bar = InlineFeedbackBar(
        dialog,
        cancel_text="Stop",
        on_cancel=dialog.stop,
        collapse_status=False,
    )
    dialog.summary = dialog.feedback_bar.status
    dialog.summary.setAccessibleName("Batch status")
    dialog.summary.setText("Choose inputs, then preview the pairs.")
    dialog.progress = dialog.feedback_bar.progress
    dialog.progress.setObjectName("batchProgress")
    dialog.progress.setFixedHeight(16)
    dialog.progress.setTextVisible(True)
    dialog.feedback_bar._sync_reserved_metrics()
    dialog.stop_button = dialog.feedback_bar.cancel_button
    layout.addWidget(dialog.feedback_bar)
    dialog.error_box = QtWidgets.QPlainTextEdit()
    dialog.error_box.setAccessibleName("Batch error")
    dialog.error_box.setProperty("role", "error")
    dialog.error_box.setReadOnly(True)
    dialog.error_box.setMaximumHeight(80)
    dialog.error_box.hide()
    layout.addWidget(dialog.error_box)
    row = QtWidgets.QHBoxLayout()
    for name, title, callback in (
        ("preview_button", "Preview pairs", dialog.preview),
        ("new_output_button", "New output folder…", dialog._choose_new_output_folder),
        ("export_button", "Export results", dialog.export_results),
        ("run_button", "Run batch", dialog.run_batch),
    ):
        button = QtWidgets.QPushButton(title)
        button.setAutoDefault(False)
        button.clicked.connect(callback)
        setattr(dialog, name, button)
        if name == "run_button":
            row.addStretch()
            button.setProperty("role", "primary")
        row.addWidget(button)
    layout.addLayout(row)
    dialog.new_output_button.hide()
    dialog.run_button.setEnabled(False)
    dialog.stop_button.setEnabled(False)
    dialog.stop_button.hide()
    dialog.export_button.setEnabled(False)


class BatchPage(QtWidgets.QWidget):
    busy_changed = QtCore.Signal()
    review_ready = QtCore.Signal(object)

    def __init__(self, command_api, execute, initial=None, parent=None):
        super().__init__(parent)
        self.setObjectName("batchWorkspace")
        self.cmd, self.execute = command_api, execute
        self.plan, self.runner, self.future = None, None, None
        self.cancel_event, self.future_kind = None, ""
        self._last_failed_items = []
        self._last_failed_indices = []
        self._plan_item_indices = ()
        self._run_started = None
        self._last_scrolled_row = -1
        self._pending_review = None
        self._draft_modified = False
        self._suppress_draft_flag = False
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pymol-batch-input")
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self._annotator_inputs = None
        self.source_scope = QtWidgets.QWidget()
        source_row = QtWidgets.QHBoxLayout(self.source_scope)
        source_row.setContentsMargins(0, 0, 0, 0)
        self.source_scope_label = QtWidgets.QLabel()
        self.source_scope_label.setWordWrap(True)
        self.source_scope_label.setProperty("role", "muted")
        self.review_source = None
        self.review_scopes = {}
        self.scope_choice = QtWidgets.QComboBox()
        self.scope_choice.setAccessibleName("Review scope")
        self.scope_choice.currentIndexChanged.connect(self._scope_changed)
        self.scope_choice.hide()
        source_row.addWidget(self.source_scope_label, 1)
        self._ensure_scope_switch()
        self.use_annotator_source = QtWidgets.QPushButton("Use review source")
        self.use_annotator_source.clicked.connect(self._apply_annotator_inputs)
        source_row.addWidget(self.use_annotator_source)
        self.source_scope.hide()
        layout.addWidget(self.source_scope)
        self.splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        self.splitter.setChildrenCollapsible(False)
        self.setup_area = _input_page(self)
        self.setup_area.setAccessibleName("Batch setup")
        layout.insertWidget(0, self.scope_choice)
        self.command_section.toggle.toggled.connect(self._reveal_recipe)
        self.table = QtWidgets.QTableView()
        self.table.setAccessibleName("Batch results")
        self.table.setMinimumHeight(112)
        self.model = PairTableModel(self)
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.setShowGrid(False)
        self.table.setTextElideMode(QtCore.Qt.ElideMiddle)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.horizontalHeader().setDefaultAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        self.table.horizontalHeader().setStretchLastSection(True)
        for index, width in enumerate((65, 220, 220, 100, 160, 180)):
            self.table.setColumnWidth(index, width)
        self.table.hide()
        self.model.modelReset.connect(lambda: self.table.setVisible(bool(self.model.rowCount())))
        self.splitter.addWidget(self.setup_area)
        self.splitter.addWidget(self.table)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.splitter.setSizes([400, 175])
        layout.addWidget(self.splitter, 1)
        _footer(self, layout)
        # The Task row is inserted at visual row 0 after its children were
        # created, so pin the focus chain to what the user sees.
        for first, second in ((self.workflow, self.review_view),
                              (self.review_view, self.source),
                              (self.source, self.mode)):
            QtWidgets.QWidget.setTabOrder(first, second)
        self.prepare_timer = QtCore.QTimer(self)
        self.prepare_timer.setInterval(30)
        self.prepare_timer.timeout.connect(self._poll_preparation)
        self.run_timer = QtCore.QTimer(self)
        self.run_timer.setInterval(0)
        self.run_timer.timeout.connect(self._advance)
        self._set_initial(initial or BatchConfig())
        self.workflow.currentIndexChanged.connect(self._mode_changed)
        self.review_view.currentIndexChanged.connect(self.invalidate)
        self.source.currentIndexChanged.connect(self._mode_changed)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.match.currentIndexChanged.connect(self._mode_changed)
        for edit in self.findChildren(QtWidgets.QLineEdit):
            edit.textChanged.connect(self.invalidate)
        for combo in (self.source, self.mode, self.match, self.a_column, self.id_column, self.b_column,
                      self.on_error, self.profile, self.target_format, self.delimiter):
            combo.currentTextChanged.connect(self.invalidate)
        self.save_b.toggled.connect(self.invalidate)
        self.commands.textChanged.connect(self._commands_changed)
        self._mode_changed()
        self._commands_changed()
        install_wheel_guard(self)
        self._pristine = initial is None
        self._draft_modified = initial is not None

    def _reveal_recipe(self, expanded):
        if expanded:
            QtCore.QTimer.singleShot(0, self._scroll_to_recipe)

    def _scroll_to_recipe(self):
        if self.command_section.toggle.isChecked():
            self.setup_area.ensureWidgetVisible(self.commands, 0, 8)

    def offer_annotator_inputs(self, config, row_count):
        """Offer the current Annotator source without replacing an open batch draft."""
        self._annotator_inputs = config
        self.source_scope_label.setText(
            f"Annotator: {Path(config.a).name} · {row_count:,} rows. Review filters stay in Annotator.")
        self.source_scope.setVisible(bool(config.a))
        self._refresh_annotator_source()

    def _ensure_scope_switch(self):
        """Also upgrade Batch pages that predate the scope switch."""
        if not hasattr(self, "_pending_review"):
            self._pending_review = None
        if hasattr(self, "switch_review_scope"):
            if not hasattr(self, "switch_review_scope_button"):
                self.switch_review_scope_button = self.switch_review_scope
            return
        if hasattr(self, "switch_review_scope_button"):
            self.switch_review_scope = self.switch_review_scope_button
            return
        self.switch_review_scope = QtWidgets.QPushButton("Switch to review scope")
        self.switch_review_scope.setAutoDefault(False)
        self.switch_review_scope.clicked.connect(self._switch_review_scope)
        self.switch_review_scope.hide()
        self.switch_review_scope_button = self.switch_review_scope
        self.source_scope.layout().insertWidget(1, self.switch_review_scope)

    def _refresh_annotator_source(self):
        self._ensure_scope_switch()
        source = self._annotator_inputs
        if self._pending_review is not None:
            incoming, scopes, preferred = self._pending_review
            count = len(scopes.get(preferred, ()))
            self.source_scope_label.setText(
                f"Draft preserved · {Path(incoming.a).name} · Review scope available: {preferred} ({count:,})"
            )
            self.use_annotator_source.hide()
            return
        if source is None:
            self.use_annotator_source.hide()
            return
        current = self.config()
        fields = ("a", "b", "source", "a_column", "id_column")
        self.use_annotator_source.setVisible(any(getattr(current, key) != getattr(source, key) for key in fields))
        self.use_annotator_source.setEnabled(self.future is None and not (self.runner and self.runner.running))

    def _apply_annotator_inputs(self):
        self._ensure_scope_switch()
        self._pristine = False
        self._pending_review = None
        self.switch_review_scope.hide()
        current = self.config()
        self.scope_choice.setCurrentIndex(self.scope_choice.findData(""))
        self._set_initial(replace(self._annotator_inputs, output=current.output, commands=current.commands,
                                  on_error=current.on_error, save_b=current.save_b))
        self._mode_changed()

    def _commands_changed(self):
        text = self.commands.toPlainText().strip()
        self.preset.setCurrentText(next((name for name, value in _PRESETS.items() if value == text), "Custom"))
        self.command_section.toggle.setText("Commands per pair · " + self.preset.currentText())
        self.invalidate()

    def _set_initial(self, config):
        self.source.setCurrentIndex(self.source.findData(config.source))
        self.mode.setCurrentIndex(self.mode.findData(config.mode))
        self.match.setCurrentIndex(self.match.findData(config.match))
        for widget, value in ((self.a_edit, config.a), (self.b_edit, config.b),
                              (self.output, config.output), (self.ids, config.ids),
                              (self.base, config.source_base), (self.encoding, config.encoding),
                              (self.distribution, config.wsl_distribution),
                              (self.a_pattern, config.a_pattern), (self.b_pattern, config.b_pattern)):
            widget.setText(value)
        self.a_column.setCurrentText(config.a_column)
        self.id_column.setCurrentText(config.id_column)
        self.profile.setCurrentText(config.mapping_profile)
        self.target_format.setCurrentText(config.target_format)
        self.delimiter.setCurrentText(config.delimiter)
        self.commands.setPlainText(config.commands)
        self.save_b.setChecked(config.save_b)
        self.on_error.setCurrentIndex(self.on_error.findData(config.on_error))
        if config.source == "csv" and config.mode == "paired":
            self.b_column.setCurrentText(config.b)
        self._pristine = False

    def _has_active_draft(self):
        if self.plan is not None or self.runner is not None:
            return True
        if self.ids.text().strip() or self.output.text().strip():
            return True
        if self.commands.toPlainText().strip() != _PRESETS["Align"]:
            return True
        return bool(self._draft_modified)

    def _apply_review_scope(self, source, scopes, preferred, *, activate=False):
        self._ensure_scope_switch()
        self._suppress_draft_flag = True
        try:
            self._pending_review = None
            self.switch_review_scope.hide()
            self.review_source = source
            self.review_scopes = scopes
            self.scope_choice.blockSignals(True)
            self.scope_choice.clear()
            for title, rows in scopes.items():
                self.scope_choice.addItem(f"{title} ({len(rows):,})", title)
            self.scope_choice.addItem("Choose a different source", "")
            self.scope_choice.setCurrentIndex(self.scope_choice.findData(preferred))
            self.scope_choice.blockSignals(False)
            self.scope_choice.show()
            self.source_scope.show()
            self.source_scope_label.show()
            self._scope_changed()
            if activate:
                self.workflow.setCurrentIndex(self.workflow.findData("review"))
                self._mode_changed()
        finally:
            self._suppress_draft_flag = False

    def _switch_review_scope(self):
        if self.busy or self._pending_review is None:
            return
        self._apply_review_scope(*self._pending_review, activate=False)
        self._draft_modified = False

    _apply_pending_review_scope = _switch_review_scope

    def offer_review(self, source, scopes, preferred, *, activate=False):
        self._ensure_scope_switch()
        if self.busy:
            self.summary.setText("Finish or stop the current batch, then reopen from the review.")
            return
        if not self._pristine or self._has_active_draft():
            # Keep the old row identities paired with the visible scope until the user switches.
            current = (self.review_source, self.review_scopes, self.scope_choice.currentData())
            incoming = (source, scopes, preferred)
            self._pending_review = incoming if incoming != current else None
            self.switch_review_scope.setVisible(self._pending_review is not None)
            self.switch_review_scope.setEnabled(True)
            self.source_scope.show()
            self.source_scope_label.show()
            if self._pending_review is None:
                self.source_scope_label.setText(f"Input scope · {self.scope_choice.currentText()}")
            self._refresh_annotator_source()
            return
        self._apply_review_scope(source, scopes, preferred, activate=activate)
        self._pristine = True
        self._draft_modified = False

    def _scope_changed(self, *args):
        scope = self.scope_choice.currentData()
        if scope in self.review_scopes:
            draft = self.config()
            if draft.a != self.review_source.a or draft.source != self.review_source.source:
                self._set_initial(replace(self.review_source, output=draft.output, commands=draft.commands,
                                          save_b=draft.save_b, on_error=draft.on_error))
            elif draft.ids:
                self.ids.clear()
            self.source_scope_label.setText(f"Input scope · {self.scope_choice.currentText()} · Preview to check pairs")
        else:
            self.source_scope_label.setText("Choose the inputs and preview the file pairs.")
        if self.workflow.currentData() == "review":
            self.run_button.setText(
                "Create review from this scope" if scope in self.review_scopes
                else "Create and open review…"
            )
        self.invalidate()

    def config(self):
        csv = self.source.currentData() == "csv"
        paired = self.mode.currentData() == "paired"
        return BatchConfig(a=self.a_edit.text().strip(),
                           b=self.b_column.currentText() if csv and paired else self.b_edit.text().strip(),
                           source=self.source.currentData(), mode=self.mode.currentData(),
                           match=self.match.currentData(), a_pattern=self.a_pattern.text(), b_pattern=self.b_pattern.text(),
                           commands=self.commands.toPlainText(), output=self.output.text().strip(),
                           ids=self.ids.text().strip(), a_column=self.a_column.currentText(),
                           id_column=self.id_column.currentText(), save_b=self.save_b.isChecked(),
                           on_error=self.on_error.currentData(), mapping_profile=self.profile.currentText(),
                           source_base=self.base.text().strip(), target_format=self.target_format.currentText(),
                           wsl_distribution=self.distribution.text().strip(), encoding=self.encoding.text(),
                           delimiter=self.delimiter.currentText(),
                           review_rows=self.review_scopes.get(self.scope_choice.currentData()))

    def _mode_changed(self, *args):
        review = self.workflow.currentData() == "review"
        self.review_view.setVisible(review)
        for widget in (self.output_label, self.output_row, self.save_b, self.on_error, self.export_button):
            widget.setVisible(not review)
        if review:
            self.new_output_button.hide()
        self.command_section.setVisible(not review)
        locked_review = review and self.scope_choice.currentData() in self.review_scopes
        self.run_button.setText("Create review from this scope" if locked_review
                                else "Create and open review…" if review else "Run batch")
        self.model.headers = ("ID", "Candidate file", "Reference file", "Status", "Last step", "Error") if review else PairTableModel.headers
        self.model.review = review
        self.model.headerDataChanged.emit(QtCore.Qt.Horizontal, 0, len(self.model.headers) - 1)
        for column in (4, 5):
            self.table.setColumnHidden(column, review)
        csv, paired = self.source.currentData() == "csv", self.mode.currentData() == "paired"
        regex = paired and not csv and self.match.currentData() == "regex"
        lineage = self.review_view.model().item(2)
        lineage.setEnabled(csv and paired)
        if not lineage.isEnabled() and self.review_view.currentData() == "lineage":
            self.review_view.setCurrentIndex(0)
        self.mode.setItemText(1, "Reference per row" if review and csv else "Match files by ID")
        self.match_box.setVisible(paired and not csv)
        self.regex_box.setVisible(regex)
        self.a_label.setText("CSV file" if csv else "Candidate folder" if regex else "Candidate pattern" if paired else "Candidate files")
        self.b_label.setText("Reference column" if csv and paired else "Reference folder" if regex else "Reference pattern" if paired else "Reference file")
        self.column_box.setVisible(csv)
        self.b_stack.setCurrentIndex(1 if csv and paired else 0)
        marker = "*" if self.match.currentData() == "glob" else "{id}"
        self.a_edit.setPlaceholderText("scores.csv" if csv else "" if regex else "A_%s.pdb" % marker if paired else "*.pdb")
        self.b_edit.setPlaceholderText("" if regex else "B_%s.pdb" % marker if paired else "reference.pdb")
        self.location_section.setVisible(csv)
        self.location_section.set_expanded(self.location_toggle.isChecked())
        self.invalidate()

    def _validate_inputs(self):
        # Strictly in-memory syntactic checks only; never call os.stat/exists on the GUI thread.
        review = self.workflow.currentData() == "review"
        csv = self.source.currentData() == "csv"
        paired = self.mode.currentData() == "paired"
        match_mode = self.match.currentData()
        regex = paired and not csv and match_mode == "regex"
        pattern_mode = paired and not csv and match_mode in ("template", "glob")

        a_text = self.a_edit.text().strip()
        if not a_text:
            set_inline_validity(
                self.a_edit, False,
                "Choose a CSV table file" if csv
                else "Choose a candidate folder" if regex
                else "Choose a candidate pattern" if paired
                else "Choose a candidate folder or file pattern",
            )
        elif pattern_mode:
            try:
                id_pattern_glob(a_text, match_mode)
            except ValueError as err:
                set_inline_validity(self.a_edit, False, str(err))
            else:
                set_inline_validity(self.a_edit, True)
        else:
            set_inline_validity(self.a_edit, True)

        if csv and paired:
            set_inline_validity(self.b_edit, True)
            set_inline_validity(
                self.b_column,
                bool(self.b_column.currentText().strip()),
                "Choose or enter a reference column",
            )
        else:
            set_inline_validity(self.b_column, True)
            b_text = self.b_edit.text().strip()
            if not b_text:
                set_inline_validity(
                    self.b_edit, False,
                    "Choose a reference folder" if regex
                    else "Choose a reference pattern" if paired
                    else "Choose a reference structure file",
                )
            elif pattern_mode:
                try:
                    id_pattern_glob(b_text, match_mode)
                except ValueError as err:
                    set_inline_validity(self.b_edit, False, str(err))
                else:
                    set_inline_validity(self.b_edit, True)
            else:
                set_inline_validity(self.b_edit, True)

        if review:
            set_inline_validity(self.output, True)
        else:
            out_text = self.output.text().strip()
            set_inline_validity(
                self.output,
                bool(out_text),
                "Choose an output directory for processed structures",
            )

        if csv:
            set_inline_validity(
                self.a_column,
                bool(self.a_column.currentText().strip()),
                "Choose or enter the candidate path column",
            )
            if paired:
                set_inline_validity(
                    self.id_column,
                    bool(self.id_column.currentText().strip()),
                    "Paired CSV processing requires an ID column",
                )
            else:
                set_inline_validity(self.id_column, True)
        else:
            set_inline_validity(self.a_column, True)
            set_inline_validity(self.id_column, True)

        for edit, label in ((self.a_pattern, "A expression"), (self.b_pattern, "B expression")):
            if not regex:
                set_inline_validity(edit, True)
            else:
                pattern = edit.text().strip()
                if not pattern:
                    set_inline_validity(edit, False, f"Enter a regular expression for {label}")
                else:
                    try:
                        compiled = re.compile(pattern)
                    except re.error as err:
                        set_inline_validity(edit, False, f"Invalid {label}: {err}")
                    else:
                        if "id" not in compiled.groupindex and compiled.groups != 1:
                            set_inline_validity(
                                edit, False,
                                f"{label} needs an (?P<id>...) group or exactly one capture group",
                            )
                        else:
                            set_inline_validity(edit, True)

    def invalidate(self, *args):
        if self.future is not None or (self.runner is not None and self.runner.running):
            return
        self._pristine = False
        if not self._suppress_draft_flag:
            self._draft_modified = True
        self.plan = self.runner = None
        self._run_started = None
        self._last_scrolled_row = -1
        self._last_failed_items = []
        self._last_failed_indices = []
        self._plan_item_indices = ()
        feedback_bar = getattr(self, "feedback_bar", None)
        if feedback_bar is not None:
            feedback_bar.clear_action()
        self.new_output_button.hide()
        if self.model.rows:
            self.model.set_rows([])
        self.run_button.setEnabled(False)
        self.export_button.setEnabled(False)
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        self.progress.hide()
        self.summary.setText("Preview the current inputs.")
        self.summary.setToolTip("")
        self._refresh_annotator_source()
        self._validate_inputs()

    @property
    def busy(self):
        return self.future is not None or (self.runner is not None and self.runner.running)

    def _busy(self, busy):
        self._ensure_scope_switch()
        focused = QtWidgets.QApplication.focusWidget()
        if busy:
            self._focus_before_busy = focused
        self.setup_area.setEnabled(not busy)
        self.scope_choice.setEnabled(not busy)
        self.switch_review_scope.setEnabled(not busy)
        self.preview_button.setEnabled(not busy)
        self.run_button.setEnabled(not busy and self.plan is not None and self.runner is None)
        feedback_bar = getattr(self, "feedback_bar", None)
        if feedback_bar is not None:
            feedback_bar.set_busy(busy, indeterminate=True)
        else:
            self.stop_button.setEnabled(busy)
            self.stop_button.setVisible(busy)
            self.progress.setVisible(busy)
            if not busy:
                self.progress.setRange(0, 1)
                self.progress.setValue(0)
        self.use_annotator_source.setEnabled(not busy)
        self.new_output_button.setEnabled(not busy)
        if busy:
            footer = (self.preview_button, self.new_output_button, self.run_button, self.export_button)
            # Disabling the form or a footer button would otherwise drop
            # keyboard focus (or eject it to a host sibling when docked) while
            # Stop is the only live action, without stealing focus if the user
            # already moved back to PyMOL's viewport.
            if (focused is None or focused in footer or focused is self.stop_button
                    or focused is self.setup_area
                    or self.setup_area.isAncestorOf(focused)):
                safe_restore_focus(self, self.stop_button, previous_focus=focused)
        else:
            restore = getattr(self, "_focus_before_busy", None)
            self._focus_before_busy = None
            if focused is None or focused is self.stop_button:
                safe_restore_focus(
                    self,
                    restore,
                    fallback=self.preview_button,
                    previous_focus=focused,
                )
        self.busy_changed.emit()

    def _error(self, exc):
        traceback.print_exception(type(exc), exc, exc.__traceback__)
        self.error_box.setPlainText(str(exc))
        self.error_box.show()

    def _prepare(self, kind, function, *args, **kwargs):
        self.error_box.hide()
        self.future_kind = kind
        self.future = self.pool.submit(function, *args, **kwargs)
        self._busy(True)
        self.progress.setRange(0, 0)
        self.summary.setText({
            "headers": "Reading CSV columns…", "write review": "Creating review…",
        }.get(kind, "Resolving candidate and reference pairs…"))
        self.prepare_timer.start()

    def read_headers(self):
        config = self.config()
        self.cancel_event = threading.Event()
        self._prepare("headers", read_csv_header, native_path(config.a),
                      encoding=config.encoding, delimiter=config.delimiter)

    def preview(self):
        config = self.config()
        if config.review_rows is not None and (config.source != self.review_source.source
                                               or config.a != self.review_source.a
                                               or (config.source == "csv" and config.a_column != self.review_source.a_column)):
            self._error(ValueError("Use the review source for this scope, or choose a different source."))
            return
        self.runner = None
        self.plan = None
        self._run_started = None
        self._last_scrolled_row = -1
        self._last_failed_items = []
        self._last_failed_indices = []
        self._plan_item_indices = ()
        feedback_bar = getattr(self, "feedback_bar", None)
        if feedback_bar is not None:
            feedback_bar.clear_action()
        self.new_output_button.hide()
        self.model.set_rows([])
        self.table.hide()
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        self.export_button.setEnabled(False)
        self.cancel_event = threading.Event()
        if self.workflow.currentData() == "review":
            self._prepare("comparison", prepare_comparison_review, config,
                          self.review_view.currentData(), self.cancel_event)
        else:
            self._prepare("pairs", prepare_batch, config, self.cancel_event)

    def _poll_preparation(self):
        if not self.future.done():
            return
        self.prepare_timer.stop()
        future, self.future = self.future, None
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        try:
            result = future.result()
            if self.future_kind == "write review":
                self.summary.setText(f"Review created: {result.parent.name}")
                self.summary.setToolTip(str(result))
                self._busy(False)
                self.review_ready.emit(result)
                return
            elif self.cancel_event is not None and self.cancel_event.is_set():
                self.summary.setText("Cancelled")
            elif self.future_kind == "headers":
                for combo in (self.a_column, self.id_column, self.b_column):
                    selected = combo.currentText()
                    combo.clear()
                    combo.addItem("")
                    combo.addItems(list(result["columns"]))
                    combo.setCurrentText(selected)
                self.summary.setText("%d columns" % len(result["columns"]))
            elif isinstance(result, ComparisonReview):
                self.plan = result
                self._plan_item_indices = ()
                rows = [dict(id=pair.identifier, A=pair.left, B=pair.right,
                             status=f"Round {result.rounds[i]}" if result.rounds else "Ready",
                             steps=[], error="") for i, pair in enumerate(result.pairs)]
                self.model.set_rows(rows)
                self.summary.setText(f"{len(rows):,} pairs ready to review")
            else:
                self.plan = result
                self._plan_item_indices = tuple(range(1, len(result.items) + 1))
                rows = [dict(id=item.pair.identifier, A=item.pair.left, B=item.pair.right,
                             status="ready", steps=[command for _, command in item.commands], error="",
                             planned_outputs=[path for path in (item.output_a, item.output_b) if path])
                        for item in result.items]
                self.model.set_rows(rows)
                scope = self.scope_choice.currentText() if result.config.review_rows is not None else ""
                self.summary.setText(f"{len(rows):,} pairs ready" + (f" · {scope}" if scope else ""))
        except InterruptedError:
            self.summary.setText("Cancelled")
        except Exception as exc:
            self._error(exc)
            self.summary.setText("Preparation failed")
        self._busy(False)

    def _create_comparison_review(self):
        start = Path(native_path(self.a_edit.text())).parent
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, "Save comparison review in", str(start))
        if folder:
            self.cancel_event = threading.Event()
            self._prepare("write review", write_comparison_review, self.plan, folder, self.cancel_event)

    def _item_original_index(self, item, position):
        plan = getattr(self, "plan", None)
        plan_items = getattr(plan, "items", ()) if plan is not None else ()
        plan_indices = getattr(self, "_plan_item_indices", ())
        if len(plan_indices) == len(plan_items) and 0 <= position < len(plan_indices):
            return plan_indices[position]
        match = re.match(r"^pp_batch_[0-9a-f]+_(\d+)_A$", getattr(item, "object_a", "") or "")
        if match:
            return int(match.group(1))
        return position + 1

    def _resolve_failed_indices(self, failed_items):
        recorded = tuple(getattr(self, "_last_failed_indices", ()))
        if len(recorded) == len(failed_items):
            return recorded
        plan = getattr(self, "plan", None)
        plan_items = getattr(plan, "items", ()) if plan is not None else ()
        resolved = []
        for fallback_pos, item in enumerate(failed_items, 1):
            found = None
            for pos, plan_item in enumerate(plan_items):
                if plan_item is item:
                    found = self._item_original_index(plan_item, pos)
                    break
            if found is None:
                match = re.match(r"^pp_batch_[0-9a-f]+_(\d+)_A$", getattr(item, "object_a", "") or "")
                found = int(match.group(1)) if match else fallback_pos
            resolved.append(found)
        return tuple(resolved)

    def _restore_retry_action(self):
        failed = getattr(self, "_last_failed_items", ())
        feedback_bar = getattr(self, "feedback_bar", None)
        if failed and feedback_bar is not None:
            feedback_bar.set_action(
                f"Retry {len(failed)} failed",
                self._retry_failed_items,
            )

    def _format_run_summary(self, *, running):
        total = len(self.plan.items) if self.plan is not None else 0
        elapsed = (
            max(0.0, time.monotonic() - self._run_started)
            if self._run_started is not None
            else 0.0
        )
        parts = [
            "%s: %d / %d completed, %d failed"
            % (self.runner.status, self.runner.completed, total, self.runner.failed)
        ]
        if running:
            idx = self.runner.index
            if 0 <= idx < len(self.runner.results):
                pair_id = self.runner.results[idx].get("id")
                if pair_id:
                    parts.append(f"Pair {pair_id}")
            if self.runner.step:
                parts.append(self.runner.step)
        parts.append(f"{elapsed:.1f} s")
        return " · ".join(parts)

    def _choose_new_output_folder(self):
        if self.busy:
            return
        next_path = _next_output_folder(self.output.text())
        if not next_path:
            self.browse_output()
            return
        self.output.setText(next_path)
        self.summary.setText(
            f"Output folder set to {Path(next_path).name} — click Preview pairs to re-preview."
        )
        self.preview_button.setEnabled(True)

    def _start_plan(self, plan, item_indices=()):
        self.error_box.hide()
        runner = BatchRunner(plan, self.cmd, self.execute)
        try:
            runner.start()
        except Exception as exc:
            runner.abort(exc)
            self._error(exc)
            self.summary.setText("Batch did not start")
            return False
        self.plan = plan
        self._plan_item_indices = (
            tuple(item_indices)
            if len(item_indices) == len(plan.items)
            else tuple(self._item_original_index(item, idx) for idx, item in enumerate(plan.items))
        )
        self.runner = runner
        self._run_started = time.monotonic()
        self._last_scrolled_row = -1
        self._last_failed_items = []
        self._last_failed_indices = []
        feedback_bar = getattr(self, "feedback_bar", None)
        if feedback_bar is not None:
            feedback_bar.clear_action()
        self.new_output_button.hide()
        self.model.set_rows(self.runner.results)
        self.export_button.setEnabled(False)
        self._busy(True)
        total = len(self.plan.items)
        status_text = self._format_run_summary(running=True)
        if feedback_bar is not None:
            feedback_bar.set_determinate_progress(
                0,
                total,
                text=status_text,
                show_cancel=True,
            )
        else:
            self.progress.setRange(0, total)
            self.progress.setValue(0)
            self.progress.show()
            self.summary.setText(status_text)
        self.run_timer.start()
        return True

    def run_batch(self):
        if self.plan is None or self.future is not None or self.runner is not None:
            return
        if isinstance(self.plan, ComparisonReview):
            return self._create_comparison_review()
        self._start_plan(self.plan, getattr(self, "_plan_item_indices", ()))

    def _advance(self):
        before = self.runner.index
        try:
            running = self.runner.advance()
        except Exception as exc:
            self.runner.abort(exc)
            self.run_timer.stop()
            self._busy(False)
            self.export_button.setEnabled(True)
            if self.workflow.currentData() != "review":
                self.new_output_button.show()
                self.new_output_button.setEnabled(True)
            self._error(exc)
            self.summary.setText(f"Batch/report failure · {_RERUN_HINT}")
            return
        self.model.refresh_rows(before, self.runner.index)
        total = len(self.plan.items)
        done = self.runner.completed + self.runner.failed
        status_text = self._format_run_summary(running=running)
        feedback_bar = getattr(self, "feedback_bar", None)
        if running:
            if feedback_bar is not None:
                feedback_bar.set_determinate_progress(
                    done, total, text=status_text, show_cancel=True
                )
            else:
                self.progress.setRange(0, total)
                self.progress.setValue(done)
                self.summary.setText(status_text)
            if 0 <= self.runner.index < self.model.rowCount() and self.runner.index != self._last_scrolled_row:
                self.table.scrollTo(self.model.index(self.runner.index, 0))
                self._last_scrolled_row = self.runner.index
            return
        report = self.runner.report()
        self.run_timer.stop()
        self._busy(False)
        self.summary.setText(f"{status_text} · {_RERUN_HINT}")
        self.export_button.setEnabled(True)
        if self.workflow.currentData() != "review":
            self.new_output_button.show()
            self.new_output_button.setEnabled(True)
        failed_indices = [
            idx for idx, row in enumerate(report["results"])
            if row["status"] == "failed" and idx < len(self.plan.items)
        ]
        self._last_failed_items = [self.plan.items[idx] for idx in failed_indices]
        self._last_failed_indices = [
            self._item_original_index(self.plan.items[idx], idx)
            for idx in failed_indices
        ]
        self._show_report_errors(report)
        if self._last_failed_items and not report["error"]:
            self._restore_retry_action()

    def _show_report_errors(self, report):
        error_text = _format_batch_errors(report)
        if error_text:
            self.error_box.setPlainText(error_text)
            self.error_box.show()
        else:
            self.error_box.hide()

    def _retry_failed_items(self):
        failed_items = list(getattr(self, "_last_failed_items", ()))
        if self.busy or not failed_items or self.plan is None or isinstance(self.plan, ComparisonReview):
            return
        config = self.plan.config
        try:
            original_stamps = {}
            original_stamps_norm = {}
            for stamp in getattr(self.plan, "stamps", ()):
                original_stamps[stamp[0]] = stamp
                original_stamps_norm[os.path.normcase(native_path(stamp[0]))] = stamp
            required_sources = dict.fromkeys(
                path for item in failed_items for path in (item.pair.left, item.pair.right)
            )
            if config.source == "csv" and config.a.strip():
                required_sources[native_path(config.a)] = None
            validated_stamps = []
            for path in required_sources:
                expected = original_stamps.get(path)
                if expected is None:
                    expected = original_stamps_norm.get(os.path.normcase(native_path(path)))
                if expected is None:
                    raise ValueError(_STALE_RETRY_MESSAGE)
                current = file_stamp(expected[0])
                if current != expected:
                    raise ValueError(_STALE_RETRY_MESSAGE)
                validated_stamps.append(expected)

            output = Path(native_path(config.output))
            token = uuid.uuid4().hex[:12]
            retry_indices = self._resolve_failed_indices(failed_items)
            retry_items = []
            for orig_index, prev in zip(retry_indices, failed_items):
                object_a, object_b, reference = (
                    "pp_batch_%s_%d_%s" % (token, orig_index, suffix)
                    for suffix in ("A", "B", "ref")
                )
                path_a = prev.output_a
                if path_a and os.path.lexists(path_a):
                    path_a = windows_long_path(
                        str(output / ("%06d_retry_%s_A_%s" % (orig_index, token[:6], Path(prev.pair.left).name)))
                    )
                path_b = prev.output_b
                if path_b and os.path.lexists(path_b):
                    path_b = windows_long_path(
                        str(output / ("%06d_retry_%s_B_%s" % (orig_index, token[:6], Path(prev.pair.right).name)))
                    )
                context = {
                    "A": object_a, "B": object_b, "id": prev.pair.identifier, "index": orig_index,
                    "A_source": prev.pair.left, "B_source": prev.pair.right,
                    "output": path_a, "output_A": path_a, "output_dir": str(output),
                }
                if path_b:
                    context["output_B"] = path_b
                commands = tuple(format_commands(config.commands, context))
                if not commands:
                    raise ValueError("At least one command is required")
                retry_items.append(
                    BatchItem(prev.pair, path_a, path_b, commands, object_a, object_b, reference)
                )
            retry_plan = BatchPlan(
                config,
                tuple(retry_items),
                tuple(validated_stamps),
                windows_long_path(str(output / ("batch-%s.json" % token))),
                windows_long_path(str(output / ("batch-%s.jsonl" % token))),
            )
        except Exception as exc:
            self._error(exc)
            self.summary.setText("Retry failed to prepare")
            self._restore_retry_action()
            return
        if not self._start_plan(retry_plan, retry_indices):
            self._restore_retry_action()

    def stop(self):
        if self.future is not None:
            if self.cancel_event is None:
                self.cancel_event = threading.Event()
            self.cancel_event.set()
            self.summary.setText("Stopping preparation")
        elif self.runner is not None and self.runner.running:
            self.runner.cancel()
            self.summary.setText("Stopping after current step")

    def browse_a(self):
        if self.source.currentData() == "csv":
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "CSV table", "", "Tables (*.csv *.tsv);;All files (*)")
        else:
            path = QtWidgets.QFileDialog.getExistingDirectory(self, "A structure directory")
        if path:
            if (self.source.currentData() == "files" and self.mode.currentData() == "paired"
                    and self.match.currentData() != "regex"):
                path = str(Path(path) / ("A_*.pdb" if self.match.currentData() == "glob" else "A_{id}.pdb"))
            self.a_edit.setText(path)
            if self.source.currentData() == "csv":
                self.read_headers()

    def browse_b(self):
        if self.mode.currentData() == "paired":
            path = QtWidgets.QFileDialog.getExistingDirectory(self, "B structure directory")
            if path and self.match.currentData() != "regex":
                path = str(Path(path) / ("B_*.pdb" if self.match.currentData() == "glob" else "B_{id}.pdb"))
        else:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Reference structure", "", "Structures (*.pdb *.cif *.mmcif *.pdb.gz *.cif.gz);;All files (*)")
        if path:
            self.b_edit.setText(path)

    def browse_output(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(self, "Output directory")
        if path:
            self.output.setText(path)

    def export_results(self):
        if self.runner is None:
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Export results", "", "JSON (*.json)")
        if not path:
            return
        temporary = None
        try:
            report = self.runner.report()
            target = Path(native_path(path))
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=target.parent,
                prefix=".batch-export-", suffix=".tmp", delete=False,
            ) as handle:
                temporary = Path(handle.name)
                json.dump(report, handle, indent=2, ensure_ascii=False)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        except Exception as exc:
            self._error(exc)
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    traceback.print_exc()
            return
        self._show_report_errors(report)

    def shutdown(self):
        """Stop active scene work before Annotator releases its scene."""
        if self.runner is not None and self.runner.running:
            self.stop()
            return False
        if self.cancel_event is not None:
            self.cancel_event.set()
        self.prepare_timer.stop()
        self.pool.shutdown(wait=False, cancel_futures=True)
        return True


def show_batch_dialog(initial=None, mode=None):
    """Open the batch page in the shared Annotator workspace."""
    from pymolplugins.annotation.plugin import show_structure_annotator_panel

    return show_structure_annotator_panel(mode)._show_batch_processing(initial=initial)
