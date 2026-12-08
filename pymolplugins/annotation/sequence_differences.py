"""Compare the current row with a loaded reference without changing their styles."""

from collections import Counter, defaultdict
from uuid import uuid4

from pymol import cmd
from pymol.Qt import QtCore, QtGui, QtWidgets
from pymol.cgo import COLOR, SPHERE

from pymolplugins.core.pymol_display import display_updates

from pymolplugins.core.sequence import align_sequence_positions, index_atom_streams
from .panel_style import apply_style


CHANGE_COLORS = {
    "Substitution": (1.0, 0.64, 0.12),
    "Insertion": (0.11, 0.85, 1.0),
    "Deletion": (1.0, 0.29, 0.67),
}


def protein_tracks(owner):
    streams = []
    for name in cmd.get_object_list(f"%{owner}"):
        state = cmd.get_object_state(name)
        atoms = cmd.get_model(f"%{name} and polymer.protein", state).atom
        streams.append((name, state, atoms))
    return index_atom_streams(streams, protein_only=True).tracks


def sequence_changes(row, reference):
    """Return residue records for differences, with insertions relative to the reference."""
    changes = []
    for i, j in align_sequence_positions(row.sequence, reference.sequence):
        left = None if i is None else row.residues[i]
        right = None if j is None else reference.residues[j]
        if left is None:
            kind = "Deletion"
        elif right is None:
            kind = "Insertion"
        elif left.one_letter != right.one_letter:
            kind = "Substitution"
        else:
            continue
        changes.append((kind, left, right))
    return changes


def _chain_key(track):
    return track.segi, track.chain


def _residue_label(record):
    return "—" if record is None else f"{record.resi} {record.one_letter}"


def _show_chains(control, tracks, preferred):
    blocked = control.blockSignals(True)
    try:
        control.clear()
        for track in tracks:
            segment = f" · {track.segi}" if track.segi else ""
            label = f"Chain {track.chain or '(blank)'}{segment} · {len(track.residues)} aa"
            control.addItem(label, track)
        selected = next((i for i, track in enumerate(tracks) if _chain_key(track) == preferred), -1)
        control.setCurrentIndex(selected if selected >= 0 or len(tracks) != 1 else 0)
    finally:
        control.blockSignals(blocked)


class SequenceDifferencesDialog(QtWidgets.QDialog):
    def __init__(self, parent, current):
        super().__init__(parent)
        self.current = current
        self.snapshot = None
        self.marker = ""
        self.marker_count = 0
        self.marker_state = None
        self.changes = []
        self.setWindowTitle("Sequence differences")
        self.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        self.resize(560, 410)

        self.reference = QtWidgets.QComboBox()
        self.row_chain = QtWidgets.QComboBox()
        self.ref_chain = QtWidgets.QComboBox()
        self.highlight = QtWidgets.QCheckBox("Highlight differences in 3D")
        self.highlight.setChecked(True)
        self.table = QtWidgets.QTableWidget(0, 3, self)
        self.table.setHorizontalHeaderLabels(("Change", "Row residue", "Reference residue"))
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.status = QtWidgets.QLabel()
        form = QtWidgets.QFormLayout()
        form.addRow("Reference", self.reference)
        form.addRow("Row chain", self.row_chain)
        form.addRow("Reference chain", self.ref_chain)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.table)
        layout.addWidget(self.status)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        buttons.rejected.connect(self.close)
        footer = QtWidgets.QHBoxLayout()
        footer.addWidget(self.highlight)
        footer.addStretch()
        footer.addWidget(buttons)
        layout.addLayout(footer)
        apply_style(self, "sequenceDifferences")

        self.reference.currentIndexChanged.connect(self._load_chains)
        self.row_chain.currentIndexChanged.connect(self._show_changes)
        self.ref_chain.currentIndexChanged.connect(self._show_changes)
        self.highlight.toggled.connect(self._highlight_changes)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.finished.connect(self._finish)
        self.refresh()
        self.timer.start(150)

    def refresh(self):
        snapshot = self.current()
        if snapshot == self.snapshot:
            if self.changes and self.highlight.isChecked() and self.marker_state != self._marker_state():
                self._highlight_changes()
            return
        self.snapshot = snapshot
        _, refs = snapshot
        current = self.reference.currentData()
        blocked = self.reference.blockSignals(True)
        try:
            self.reference.clear()
            for name, label in refs:
                self.reference.addItem(label, name)
            index = self.reference.findData(current)
            self.reference.setCurrentIndex(index if index >= 0 else 0)
        finally:
            self.reference.blockSignals(blocked)
        self._load_chains()

    def _load_chains(self):
        owner, _ = self.snapshot
        ref = self.reference.currentData()
        previous_row, previous_ref = self.row_chain.currentData(), self.ref_chain.currentData()
        try:
            rows = protein_tracks(owner) if owner and ref else ()
            refs = protein_tracks(ref) if rows else ()
            _show_chains(self.row_chain, rows, _chain_key(previous_row or rows[0]) if rows else None)
            row = self.row_chain.currentData()
            key = _chain_key(previous_ref or row) if refs and (previous_ref or row) else None
            _show_chains(self.ref_chain, refs, key)
            self._show_changes()
        except Exception as error:
            self.changes = []
            self._highlight_changes()
            self.table.setRowCount(0)
            self.status.setText(str(error).strip() or type(error).__name__)

    def _show_changes(self):
        row, reference = self.row_chain.currentData(), self.ref_chain.currentData()
        self.changes = sequence_changes(row, reference) if row is not None and reference is not None else []
        self.table.setRowCount(len(self.changes))
        counts = Counter()
        for i, (kind, left, right) in enumerate(self.changes):
            counts[kind] += 1
            for j, label in enumerate((kind, _residue_label(left), _residue_label(right))):
                item = QtWidgets.QTableWidgetItem(label)
                if j == 0:
                    item.setData(QtCore.Qt.DecorationRole, QtGui.QColor.fromRgbF(*CHANGE_COLORS[kind]))
                self.table.setItem(i, j, item)
        if counts:
            message = " · ".join(f"{counts[kind]} {kind.lower()}{'s' if counts[kind] != 1 else ''}"
                                 for kind in ("Substitution", "Insertion", "Deletion") if counts[kind])
        elif row is not None and reference is not None:
            message = "No sequence differences"
        elif self.reference.currentIndex() < 0:
            message = "Waiting for a loaded reference"
        elif self.row_chain.count() == 0 or self.ref_chain.count() == 0:
            message = "Both structures need a protein chain"
        else:
            message = "Choose a row chain and a reference chain"
        self.status.setText(message)
        self._highlight_changes()

    def _marker_state(self):
        owners = {(record.object, record.state) for _, left, right in self.changes
                  for record in (left, right) if record is not None}
        enabled = set(cmd.get_names("objects", enabled_only=1))
        return tuple((name, state, tuple(cmd.get_object_matrix(name, state) or ()))
                     for name, state in sorted(owners) if name in enabled)

    def _highlight_changes(self):
        with display_updates(cmd):
            self._clear_marker()
            if not self.highlight.isChecked() or not self.changes:
                return
            self.marker_state = self._marker_state()
            visible = {(name, state) for name, state, _ in self.marker_state}
            indices = defaultdict(set)
            for kind, left, right in self.changes:
                for record in (left, right):
                    if record is not None and (record.object, record.state) in visible:
                        indices[kind, record.object, record.state].add(
                            record.atom_names.get("CA", record.atom_indices)[0]
                        )
            cgo = []
            for (kind, name, state), atoms in indices.items():
                selection = f"(%{name} and index {'+'.join(map(str, sorted(atoms)))})"
                points = cmd.get_coords(selection, state)
                if points is not None and len(points):
                    cgo.extend((COLOR, *CHANGE_COLORS[kind]))
                    for point in points:
                        cgo.extend((SPHERE, *map(float, point), 0.65))
                    self.marker_count += len(points)
            if cgo:
                self.marker = f"sa_sequence_diff_{uuid4().hex}"
                enabled = set(cmd.get_names("selections", enabled_only=1))
                try:
                    cmd.load_cgo(cgo, self.marker, zoom=0)
                finally:
                    # Loading an object can hide the user's active selections.
                    for name in enabled - set(cmd.get_names("selections", enabled_only=1)):
                        cmd.enable(name)

    def _clear_marker(self):
        if self.marker:
            cmd.delete(self.marker)
            self.marker = ""
        self.marker_count = 0

    def _finish(self):
        self.timer.stop()
        self._clear_marker()
