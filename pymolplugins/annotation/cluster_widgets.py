"""Cluster the filtered review candidates and switch between group views."""

from concurrent.futures import ThreadPoolExecutor
import os
import threading
import time

from pymol.Qt import QtCore, QtWidgets

from pymolplugins.core.diagnostics import record_error
from pymolplugins.ui.interactions import confirm_destructive

from .cluster_review import cluster_dependencies, cluster_on_source, compile_cluster_score, rank_clusters
from .filtering import column_expression
from .panel_style import apply_style


class ClusterTable(QtCore.QAbstractTableModel):
    headers = ("Cluster", "Members", "Representative", "Source", "Score")

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []
        self.numbers = {}

    def update(self, rows, numbers):
        self.beginResetModel()
        self.rows, self.numbers = rows, numbers
        self.endResetModel()

    def rowCount(self, parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role):
        if role == QtCore.Qt.DisplayRole and orientation == QtCore.Qt.Horizontal:
            return self.headers[section]

    def data(self, index, role=QtCore.Qt.DisplayRole):
        if not index.isValid() or role not in (QtCore.Qt.DisplayRole, QtCore.Qt.ToolTipRole):
            return None
        cluster = self.rows[index.row()]
        score = "—" if cluster.score is None else f"{cluster.score:.6g}"
        return (self.numbers[cluster.key], len(cluster.members), cluster.label,
                cluster.source or "All sources", score)[index.column()]


class ClusterDialog(QtWidgets.QDialog):
    def __init__(self, parent, rows, columns, source, current, show_view, *, sort="", higher=True):
        super().__init__(parent)
        self.rows, self.columns, self.source = rows, columns, source
        self.is_current, self.show_view = current, show_view
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pymol-cluster")
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(125)
        self.timer.timeout.connect(self._poll)
        self.cancel_event = None
        self.future = None
        self.result = None
        self.setWindowTitle("Cluster review candidates")
        self.resize(540, 375)
        self._build(sort, higher)

    def _build(self, sort, higher):
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(5)
        layout.addWidget(QtWidgets.QLabel(f"{len(self.rows):,} candidates in the current filter"))
        self.inputs = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(self.inputs)
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(2)
        self.method = _combo((("Sequence", "sequence"), ("Structure", "structure"),
                              ("Sequence and structure", "both"), ("Protein complexes", "complex"),
                              ("Pocket sequence", "pocket")))
        local = (("Windows (native)", "windows"), ("WSL", "wsl")) if os.name == "nt" else (("This computer", "native"),)
        locations = ((f"SSH · {self.source.profile}", "ssh"), *local) if self.source else local
        self.location = _combo(locations)
        self.location.setEnabled(len(locations) > 1)
        self.sequence = _combo((("Read from structure", ""), *((name, name) for name in self.columns)))
        if "sequence" in self.columns and all(row.metadata.get("sequence") for row in self.rows):
            self.sequence.setCurrentIndex(self.sequence.findData("sequence"))
        source_columns = (("No source grouping", ""), *((name, name) for name in self.columns))
        self.source_column = _combo(source_columns)
        for preferred in ("source_method", "model_type", "structure_source", "source"):
            if preferred in self.columns:
                self.source_column.setCurrentIndex(self.source_column.findData(preferred))
                break
        self.chain = QtWidgets.QLineEdit()
        self.ligand_names = QtWidgets.QLineEdit()
        self.ligand_names.setPlaceholderText("Auto, or residue names separated by commas")
        self.ligand_names.setToolTip("Auto uses carbon-containing non-polymer residues in each structure.")
        self.radius = QtWidgets.QDoubleSpinBox()
        self.radius.setRange(0.1, 99.9)
        self.radius.setValue(5)
        self.radius.setSuffix(" Å")
        self.max_mismatches = QtWidgets.QSpinBox()
        self.max_mismatches.setRange(0, 9999)
        self.max_mismatches.setToolTip("0 groups identical pocket sequences. Higher thresholds link sequences by Hamming distance.")
        self.identity, self.tm, self.coverage = (_percentage(value) for value in (90, 70, 80))
        self.threads = QtWidgets.QSpinBox()
        self.threads.setRange(1, 32)
        self.threads.setValue(2)
        for label, field in (("Cluster by", self.method), ("Run on", self.location), ("Sequence", self.sequence),
                             ("Structure source", self.source_column),
                             ("Protein chain", self.chain), ("Minimum sequence identity", self.identity),
                             ("Minimum TM-score", self.tm), ("Coverage on both sides", self.coverage),
                             ("CPU threads", self.threads), ("Ligand residue names", self.ligand_names),
                             ("Pocket radius", self.radius), ("Max. mismatches", self.max_mismatches)):
            form.addRow(label, field)
        self.method.currentIndexChanged.connect(lambda: self._fields(form))
        self.sequence.currentIndexChanged.connect(lambda: self._fields(form))
        self._fields(form)
        layout.addWidget(self.inputs)
        rank = QtWidgets.QHBoxLayout()
        self.score = _combo((("", ""), *((column_expression(name), name) for name in self.columns)))
        self.score.setEditable(True)
        self.score.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.score.setMinimumContentsLength(12)
        self.score.setInsertPolicy(QtWidgets.QComboBox.NoInsert)
        self.score.lineEdit().setPlaceholderText("Column or expression, e.g. ipsae - 0.1 * rmsd")
        if sort:
            self.score.setEditText(column_expression(sort))
        self.direction = _combo((("Higher is better", True), ("Lower is better", False)))
        self.direction.setCurrentIndex(0 if higher else 1)
        self.display_mode = _combo((("One per sequence cluster", "sequence"),
                                    ("One per source", "source")))
        rank.addWidget(QtWidgets.QLabel("Representative score"))
        rank.addWidget(self.score, 1)
        rank.addWidget(self.direction)
        rank.addWidget(QtWidgets.QLabel("Display"))
        rank.addWidget(self.display_mode)
        layout.addLayout(rank)

        self.table = QtWidgets.QTableView()
        self.model = ClusterTable(self)
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.table.doubleClicked.connect(lambda _index: self._show_members())
        self.table.setMinimumHeight(80)
        layout.addWidget(self.table, 1)
        self.status = QtWidgets.QLabel("Leave the score blank to use the original row order.")
        self.status.setWordWrap(True)
        self.status.setTextFormat(QtCore.Qt.PlainText)
        layout.addWidget(self.status)
        actions = QtWidgets.QHBoxLayout()
        execution = QtWidgets.QHBoxLayout()
        self.all = _button("Full list", self._show_all)
        self.representatives = _button("Representatives", self._show_representatives)
        self.members = _button("Members", self._show_members)
        self.ensemble = _button("Ensemble", self._show_ensemble)
        self.all.setToolTip("Show the full filtered list")
        self.representatives.setToolTip("Show representatives using the selected display mode. Use ← / → to step through them.")
        self.members.setToolTip("Show members of the selected cluster. Use ← / → to step through them.")
        self.ensemble.setToolTip("Add every structure in the selected sequence cluster to Compare mode")
        self.compare = _button("Compare PPI…", self._compare_members)
        self.compare.setToolTip("Compare interface contacts within this cluster using its representative as reference")
        self.table.selectionModel().currentChanged.connect(self._update_member_actions)
        self.cancel = _button("Cancel", self._cancel)
        self.check = _button("Check tools", lambda: self._setup(False))
        self.install = _button("Install tools…", lambda: self._setup(True))
        self.check.setToolTip("Check clustering dependencies")
        self.install.setToolTip("Install clustering dependencies")
        self.location.currentIndexChanged.connect(self._environment_actions)
        self.run = _button("Run clustering", self._start)
        self.run.setProperty("role", "primary")
        self.score.lineEdit().returnPressed.connect(self._show_representatives)
        self.display_mode.currentIndexChanged.connect(self._show_representatives)
        self.source_column.currentIndexChanged.connect(self._source_changed)
        execution.addWidget(self.run)
        execution.addWidget(self.check)
        execution.addWidget(self.install)
        execution.addWidget(self.cancel)
        execution.addStretch()
        layout.insertLayout(3, execution)
        for button in (self.all, self.representatives, self.members, self.ensemble, self.compare):
            actions.addWidget(button)
        layout.addLayout(actions)
        apply_style(self, "clusterReview")
        self._set_running(False)

    def _fields(self, form):
        method = self.method.currentData()
        sequence = method in {"sequence", "both"}
        pocket = method == "pocket"
        self.chain.setPlaceholderText("All protein chains, or enter a chain ID" if pocket
                                      else "Auto for one protein chain, or enter the exact chain ID")
        for field, visible in ((self.sequence, sequence), (self.identity, sequence),
                               (self.tm, method in {"structure", "both", "complex"}),
                               (self.coverage, not pocket), (self.threads, not pocket),
                               (self.ligand_names, pocket), (self.radius, pocket), (self.max_mismatches, pocket),
                               (self.chain, method != "complex" and (method != "sequence" or not self.sequence.currentData()))):
            field.setVisible(visible)
            form.labelForField(field).setVisible(visible)

    def _set_running(self, running):
        self.inputs.setEnabled(not running)
        self.display_mode.setEnabled(not running)
        self.run.setEnabled(not running)
        self.representatives.setEnabled(not running and self.result is not None)
        self.cancel.setVisible(running)
        self._environment_actions()
        self._update_member_actions()

    def _environment_actions(self):
        self.check.setEnabled(self.future is None)
        self.install.setVisible(self.location.currentData() in {"ssh", "windows"})
        self.install.setEnabled(self.future is None)

    def _setup(self, install):
        if self.future is not None:
            return
        backend = self.location.currentData()
        method = self.method.currentData()
        need_file = method != "sequence" or not self.sequence.currentData()
        self.run_where = self.location.currentText()
        if install and not confirm_destructive(
            self,
            "Install clustering dependencies",
            f"Download the clustering tools into your user directory on {self.run_where}?",
            confirm_text="Install tools",
            detail="Existing clustering tool files in your user directory may be updated or replaced.",
        ):
            return
        self.operation = "Installing dependencies" if install else "Checking dependencies"
        self.cancel_event = threading.Event()
        self.started = time.monotonic()
        remote = self.source if backend == "ssh" else None
        self.future = self.pool.submit(cluster_dependencies, method, need_file, remote=remote,
                                       backend=backend, install=install, cancel_event=self.cancel_event)
        self._set_running(True)
        self.timer.start()
        self._poll()

    def _show_dependencies(self, result):
        versions = ", ".join(f"{name} {version}" for name, version in result["available"].items())
        if result["ready"]:
            self.status.setText(f"Ready on {self.run_where} · {versions}")
        else:
            missing = ", ".join(result["missing"])
            hint = " · Choose WSL or SSH for Foldseek." if self.location.currentData() == "windows" and "foldseek" in result["missing"] else ""
            self.status.setText(f"Missing on {self.run_where} · {missing}{hint}")
        paths = [f"{tool} · {path}" for tool, path in result.get("paths", {}).items()]
        self.status.setToolTip("\n".join([result["environment"], *paths]))

    def _start(self):
        try:
            if not self.is_current():
                raise ValueError("The dataset or filter changed. Reopen Cluster to use the current candidates.")
            compile_cluster_score(self.score.currentText(), self.columns)
        except ValueError as error:
            record_error()
            self.status.setText(str(error))
            return
        method = self.method.currentData()
        options = {"method": method, "chain": self.chain.text().strip(),
                   "sequence_column": self.sequence.currentData() if method in {"sequence", "both"} else "",
                   "identity": self.identity.value() / 100, "tm": self.tm.value() / 100,
                   "coverage": self.coverage.value() / 100, "threads": self.threads.value()}
        if method == "pocket":
            options.update(ligand_names=self.ligand_names.text().strip(), radius=self.radius.value(),
                           max_mismatches=self.max_mismatches.value())
        self.cancel_event = threading.Event()
        self.started = time.monotonic()
        self.run_where = self.location.currentText()
        backend = self.location.currentData()
        remote = self.source if backend == "ssh" else None
        self.operation = "Clustering"
        self.future = self.pool.submit(cluster_on_source, self.rows, options, remote=remote,
                                       backend=backend, cancel_event=self.cancel_event)
        self.status.setToolTip("")
        self._set_running(True)
        self.timer.start()
        self._poll()

    def _poll(self):
        if not self.is_current():
            self._cancel()
        if not self.future.done():
            message = "Cancelling…" if self.cancel_event.is_set() else f"{self.operation} on {self.run_where}"
            self.status.setText(f"{message} · {time.monotonic() - self.started:.1f} s")
            return
        self.timer.stop()
        future, self.future = self.future, None
        if self.cancel_event.is_set():
            self.status.setText(f"{self.operation} cancelled.")
        else:
            try:
                result = future.result()
                if self.operation == "Clustering":
                    self.result = result
                    self.model.update([], {})
                    self._show_representatives()
                else:
                    self._show_dependencies(result)
            except Exception as error:
                detail = str(error).strip() or type(error).__name__
                self.status.setText(detail.splitlines()[0])
                self.status.setToolTip(detail)
        self._set_running(False)

    def _source_changed(self):
        if self.display_mode.currentData() == "source":
            self._show_representatives()

    def _show_representatives(self):
        if self.result is None or self.future is not None:
            return
        selected = self.table.currentIndex().row()
        previous = self.model.rows[selected].members[0] if 0 <= selected < len(self.model.rows) else None
        try:
            score = compile_cluster_score(self.score.currentText(), self.columns)
            source_column = self.source_column.currentData() if self.display_mode.currentData() == "source" else ""
            if self.display_mode.currentData() == "source" and not source_column:
                raise ValueError("Choose a Structure source column before using One per source.")
            rows = rank_clusters(self.rows, self.result["groups"], score, self.direction.currentData(), source_column)
        except ValueError as error:
            self.model.update([], {})
            self._update_member_actions()
            record_error()
            self.status.setText(str(error))
            return
        if not rows:
            return
        groups = dict.fromkeys(row.group_key for row in rows)
        group_numbers = {group: index for index, group in enumerate(groups, 1)}
        numbers = {row.key: group_numbers[row.group_key] for row in rows}
        self.model.update(rows, numbers)
        selected = next((i for i, row in enumerate(rows) if previous in row.members), 0)
        self.table.selectRow(selected)
        skipped = self.result["skipped"]
        missing = sum(row.score is None for row in rows) if score else 0
        positions = self.result.get("pocket_positions")
        mode = "source representatives" if self.display_mode.currentData() == "source" else "sequence representatives"
        self.status.setText(f"{len(rows):,} {mode} · {len(groups):,} sequence clusters · {len(self.result['groups']):,} members"
                            + (f" · {len(positions):,} pocket positions" if positions is not None else "")
                            + (f" · {len(skipped):,} skipped" if skipped else "")
                            + (f" · {missing:,} representatives without a score" if missing else ""))
        labels = {row.id: row.display_name for row in self.rows if row.id in skipped}
        reasons = [f"{labels.get(key, key)}: {value}" for key, value in list(skipped.items())[:15]]
        self.status.setToolTip("\n".join(reasons))
        title = "Source representatives" if self.display_mode.currentData() == "source" else "Cluster representatives"
        self._request_view(tuple(row.members[0] for row in rows), title)

    def _request_view(self, ids, title, *, compare=False, ensemble=False):
        if not self.is_current():
            self.status.setText("The dataset or filter changed. Reopen Cluster to use the current candidates.")
            return False
        opened = self.show_view(ids, title, compare=compare, ensemble=ensemble)
        if not opened:
            self.status.setText("Wait for the current table operation, then try again.")
            return False
        return True

    def _show_members(self):
        row = self.table.currentIndex().row()
        if 0 <= row < len(self.model.rows):
            cluster = self.model.rows[row]
            self._request_view(cluster.members, f"Cluster {self.model.numbers[cluster.key]} members")

    def _show_ensemble(self):
        row = self.table.currentIndex().row()
        if 0 <= row < len(self.model.rows):
            cluster = self.model.rows[row]
            self._request_view(
                cluster.all_members,
                f"Cluster {self.model.numbers[cluster.key]} ensemble",
                ensemble=True,
            )

    def _update_member_actions(self):
        row = self.table.currentIndex().row()
        ready = self.future is None and 0 <= row < len(self.model.rows)
        self.members.setEnabled(ready)
        self.ensemble.setEnabled(ready)
        self.compare.setEnabled(ready and len(self.model.rows[row].members) > 1)

    def _compare_members(self):
        row = self.table.currentIndex().row()
        if 0 <= row < len(self.model.rows):
            cluster = self.model.rows[row]
            if len(cluster.members) > 1 and self._request_view(
                cluster.members, f"Cluster {self.model.numbers[cluster.key]} members", compare=True
            ):
                self.hide()

    def _show_all(self):
        self._request_view((), "")

    def _cancel(self):
        if self.future is not None:
            self.cancel_event.set()

    def closeEvent(self, event):
        self._cancel()
        super().closeEvent(event)

    def dispose(self):
        self._cancel()
        self.timer.stop()
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.close()
        self.deleteLater()


def _combo(entries):
    control = QtWidgets.QComboBox()
    for label, value in entries:
        control.addItem(label, value)
    return control


def _percentage(value):
    control = QtWidgets.QSpinBox()
    control.setRange(10, 100)
    control.setValue(value)
    control.setSuffix("%")
    return control


def _button(label, action):
    control = QtWidgets.QPushButton(label)
    control.setAutoDefault(False)
    control.setProperty("role", "compact")
    control.clicked.connect(action)
    return control
