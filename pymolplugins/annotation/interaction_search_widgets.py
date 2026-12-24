"""Search the loaded review dataset for contacts at selected sites."""

from concurrent.futures import CancelledError
from queue import Empty, SimpleQueue
from threading import Event
from time import monotonic

from pymol import CmdException, cmd
from pymol.Qt import QtCore, QtWidgets

from .interaction_search import capture_query, scan_interaction_rows
from .panel_style import apply_style
from .pocket_jobs import FileWorkers, reader_settings
from .reference_track import hidden_reference_rows
from pymolplugins.core.diagnostics import record_error


class InteractionSearchDialog(QtWidgets.QDialog):
    def __init__(self, panel, owner):
        super().__init__(panel)
        self.panel, self.owner = panel, owner
        self.future = None
        self.closed = False
        self.setWindowTitle("Find rows by interaction")
        self.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        self._build()
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(125)
        self.timer.timeout.connect(self._poll)

    def _build(self):
        form = QtWidgets.QFormLayout(self)
        self.kind = QtWidgets.QComboBox()
        for label, kinds in (("Polar or π stacking", (True, True)), ("Polar", (True, False)),
                             ("π stacking", (False, True))):
            self.kind.addItem(label, kinds)
        self.kind.setToolTip("Polar includes donor–acceptor contacts and salt bridges.")
        self.partner = QtWidgets.QComboBox()
        for label, value in (("Any other residue", "any"), ("Small molecules", "ligand"),
                             ("Protein residues", "protein"), ("Within the selection", "selection")):
            self.partner.addItem(label, value)
        self.whole_residues = QtWidgets.QCheckBox("Expand picked atoms to whole residues")
        form.addRow("Interaction", self.kind)
        form.addRow("Partner", self.partner)
        form.addRow(self.whole_residues)
        self.status = QtWidgets.QLabel("Select atoms or residues in the current candidate.")
        self.status.setTextFormat(QtCore.Qt.PlainText)
        self.status.setWordWrap(True)
        form.addRow(self.status)
        actions = QtWidgets.QDialogButtonBox()
        self.find = actions.addButton("Find rows", QtWidgets.QDialogButtonBox.ActionRole)
        self.find.setProperty("role", "primary")
        self.clear_matches = actions.addButton("Clear matches", QtWidgets.QDialogButtonBox.ActionRole)
        self.cancel = actions.addButton("Cancel", QtWidgets.QDialogButtonBox.RejectRole)
        self.find.clicked.connect(self._start)
        self.clear_matches.clicked.connect(self._clear_matches)
        self.cancel.clicked.connect(self._cancel)
        form.addRow(actions)
        apply_style(self, "interactionSearch")
        self._set_running(False)

    def _ready(self):
        panel, state = self.panel, self.owner.STATE
        return (not panel._closed and not panel._csv_task_id and panel._pending_navigation is None
                and not panel._batch_is_busy() and panel._table_mode != "preview" and state.current_object
                and state.all_entries and state.source_mode != "groups")

    def _source_key(self):
        state = self.owner.STATE
        return state.dataset_generation, state.filter_text, hidden_reference_rows(state.reference_track)

    def _start(self):
        if self.future is not None:
            return
        if not self._ready():
            self.status.setText("Open a structure dataset and wait for the current row to load.")
            return
        state = self.owner.STATE
        try:
            polar, stacking = self.kind.currentData()
            query = capture_query(cmd, state.current_object, whole_residues=self.whole_residues.isChecked(),
                                  partner=self.partner.currentData(), polar=polar, stacking=stacking)
            self.source_key = self._source_key()
            rows = tuple(self.owner._view_entries(state.all_entries, hidden_rows=self.source_key[-1]))
            if not rows:
                raise ValueError("No candidates match the current filter.")
            settings = reader_settings(cmd)
            context = self.owner._materialization_context()
        except (CmdException, ValueError, RuntimeError) as error:
            record_error(error)
            self.status.setText(str(error))
            return

        def path_for(entry, cancel):
            prepared = self.owner._materialize_entry(entry, context, cancel_event=cancel)
            return self.owner._long_path(prepared.path)

        self.total = len(rows)
        self.row_labels = {row.id: row.display_name for row in rows}
        self.cancel_event, self.workers = Event(), FileWorkers()
        self.progress, self.checked = SimpleQueue(), 0
        self.started = monotonic()
        self.status.setToolTip("")
        self.future = self.owner._get_bg_executor().submit(
            scan_interaction_rows, rows, path_for, settings, query, self.workers, self.cancel_event, self.progress.put)
        self._set_running(True)
        self.timer.start()
        self._poll()

    def _poll(self):
        if self.source_key != self._source_key():
            self._cancel()
        if not self.future.done():
            if not self.cancel_event.is_set():
                try:
                    while True:
                        self.checked = self.progress.get_nowait()
                except Empty:
                    pass
                self.status.setText(f"Searching {self.checked:,} / {self.total:,} rows · {monotonic() - self.started:.1f} s")
            return
        if not self.cancel_event.is_set() and self.panel._pending_navigation is not None:
            self.status.setText("Waiting for the current row to load…")
            return
        future, self.future = self.future, None
        self.timer.stop()
        self._set_running(False)
        if self.cancel_event.is_set():
            self.status.setText("Search cancelled.")
            return
        try:
            self._show_matches(*future.result())
        except CancelledError:
            self.status.setText("Search cancelled.")
        except Exception as error:
            record_error(error)
            self.status.setText(str(error) or type(error).__name__)

    def _show_matches(self, matches, unmapped, failed):
        polar = sum(bool(counts[0]) for counts in matches.values())
        stacks = sum(bool(counts[1]) for counts in matches.values())
        summary = f"{len(matches):,} / {self.total:,} rows · {polar:,} polar · {stacks:,} π stacking"
        if unmapped:
            summary += f" · {unmapped:,} without selected sites"
        if failed:
            summary += f" · {len(failed):,} skipped"
        self.status.setText(summary)
        self.status.setToolTip("\n".join(f"{self.row_labels[key]}: {error}" for key, error in list(failed.items())[:12]))
        if matches and self._ready():
            self.panel._apply_view(cluster_scope={"kind": "interactions", "ids": tuple(matches),
                                                  "title": "Interaction matches"},
                                   on_applied=self._enable_clear)
        elif matches:
            self.status.setText(summary + " · Wait for the current navigation and run again.")
        elif not failed or len(failed) < self.total:
            self._clear_matches()

    def _enable_clear(self):
        if not self.closed:
            self.clear_matches.setEnabled(True)

    def _clear_matches(self):
        if self.owner.STATE.cluster_scope.get("kind") == "interactions" and not self.panel._csv_task_id:
            self.panel._clear_interaction_matches()
            self.clear_matches.setEnabled(False)

    def _set_running(self, running):
        for control in (self.kind, self.partner, self.whole_residues, self.find):
            control.setEnabled(not running)
        self.clear_matches.setEnabled(not running and self.owner.STATE.cluster_scope.get("kind") == "interactions")
        self.cancel.setText("Cancel" if running else "Close")

    def _cancel(self):
        if self.future is not None:
            if not self.cancel_event.is_set():
                self.cancel_event.set()
                self.workers.close()
                self.future.cancel()
            self.status.setText("Cancelling…")
        else:
            self.close()

    def done(self, result):
        self.closed = True
        if self.future is not None:
            self._cancel()
            self.timer.stop()
        super().done(result)
