"""Compare protein chains in the current review row and another structure."""

from collections import Counter, defaultdict
from uuid import uuid4

from pymol import CmdException, cmd
from pymol.Qt import QtCore, QtGui, QtWidgets
from pymol.cgo import COLOR, SPHERE

from pymolplugins.core.diagnostics import record_error
from pymolplugins.core.pymol_display import display_updates
from pymolplugins.core.pymol_groups import group_parent_snapshot

from pymolplugins.alignment import preserve_alignment_selections
from pymolplugins.core.sequence import align_sequence_positions, index_atom_streams
from .panel_style import apply_style
from .scene_groups import ancestors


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
        separate_objects = len({track.object for track in tracks}) > 1
        for track in tracks:
            prefix = f"{track.object} · " if separate_objects else ""
            segment = f" · {track.segi}" if track.segi else ""
            label = f"{prefix}Chain {track.chain or '(blank)'}{segment} · {len(track.residues)} aa"
            control.addItem(label, track)
        matching = [i for i, track in enumerate(tracks) if preferred and _chain_key(track) == _chain_key(preferred)]
        selected = next((i for i in matching if tracks[i].object == preferred.object),
                        matching[0] if matching else -1)
        control.setCurrentIndex(selected if selected >= 0 or len(tracks) != 1 else 0)
    finally:
        control.blockSignals(blocked)


def _show_targets(control, items, preferred, placeholder=None):
    blocked = control.blockSignals(True)
    try:
        control.clear()
        if placeholder:
            control.addItem(placeholder, None)
        for key, label in items:
            control.addItem(label, key)
        index = control.findData(preferred)
        control.setCurrentIndex(index if index >= 0 else 0)
    finally:
        control.blockSignals(blocked)


def _ca_selection(track):
    indices = [str(res.atom_names["CA"][0]) for res in track.residues if "CA" in res.atom_names]
    return f"%{track.object} and index {'+'.join(indices)}" if len(indices) >= 3 else ""


class SequenceRowOverlay:
    def __init__(self, load, long_path, scene_objects):
        self.load = load
        self.long_path = long_path
        parents = group_parent_snapshot(cmd) if scene_objects else {}
        self.parents = {name: ancestors(name, parents) for name in scene_objects}
        self.entry = None
        self.scene_source = ""
        self.direct_scene = False
        self.pending = None
        self.name = ""
        self.error = ""

    def select(self, entry):
        if entry is self.entry:
            return
        self.clear()
        if entry is not None:
            self.entry = entry
            try:
                self.pending = self.load(entry)
            except Exception as error:
                self.error = str(error).strip() or type(error).__name__

    @property
    def structure(self):
        return self.scene_source if self.direct_scene else self.name

    def visible(self, name, enabled):
        return name in enabled and all(group in enabled for group in self.parents.get(name, ()))

    def select_scene(self, source):
        visible = self.visible(source, set(cmd.get_names("objects", enabled_only=1)))
        if source == self.scene_source and visible == self.direct_scene:
            return
        self.clear()
        if source:
            self.scene_source = source
            self.direct_scene = visible
            if not visible:
                self._make_overlay(lambda name: cmd.create(name, f"%{source}",
                                                           source_state=cmd.get_object_state(source),
                                                           target_state=1, zoom=0))

    def finish(self):
        if self.pending is None or not self.pending[0].done():
            return False
        future, _ = self.pending
        self.pending = None
        self._make_overlay(lambda name: cmd.load(self.long_path(future.result().path), name, zoom=0, quiet=1))
        return True

    def _make_overlay(self, load):
        try:
            from .comparison import _style_overlay

            self.name = f"_sa_sequence_row_{uuid4().hex}"
            enabled = set(cmd.get_names("selections", enabled_only=1))
            with display_updates(cmd):
                try:
                    load(self.name)
                    if cmd.get_type(self.name) != "object:molecule":
                        raise ValueError("The row did not load as a molecular structure")
                    _style_overlay(self.name, "gray70")
                finally:
                    for selection in enabled - set(cmd.get_names("selections", enabled_only=1)):
                        cmd.enable(selection)
        except Exception as error:
            if self.name:
                cmd.delete(self.name)
                self.name = ""
            self.error = str(error).strip() or type(error).__name__

    def align(self, row, target):
        mobile, stationary = _ca_selection(target), _ca_selection(row)
        if not mobile or not stationary:
            return False
        try:
            with preserve_alignment_selections(cmd):
                rmsd, count, *_ = cmd.align(mobile, stationary, cycles=0, quiet=1,
                                             mobile_state=target.state, target_state=row.state)
            return count >= 3 and rmsd >= 0
        except CmdException:
            return False

    def clear(self):
        self.entry, self.scene_source, self.error = None, "", ""
        self.direct_scene = False
        if self.pending is not None:
            future, cancel = self.pending
            self.pending = None
            cancel.set()
            future.cancel()
        if self.name:
            cmd.delete(self.name)
            self.name = ""


class SequenceDifferencesDialog(QtWidgets.QDialog):
    def __init__(self, parent, current, entries, selected, load_row, long_path, scene):
        super().__init__(parent)
        self.current = current
        self.entries = {entry.id: entry for entry in entries}
        self.row_choice = selected if selected in self.entries else None
        self.scene = scene
        self.scene_objects = tuple(dict.fromkeys(name for names in scene.values() for name in names))
        selected_objects = scene.get(selected, ())
        self.scene_choice = selected_objects[0] if len(selected_objects) == 1 else None
        self.row_overlay = SequenceRowOverlay(load_row, long_path, self.scene_objects)
        self.snapshot = None
        self.marker = ""
        self.marker_count = 0
        self.marker_state = None
        self.changes = []
        self.setWindowTitle("Sequence differences")
        self.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        self.resize(560, 410)

        self.source = QtWidgets.QComboBox()
        self.source.addItem("Reference", "reference")
        if len(self.entries) > 1:
            self.source.addItem("CSV row", "row")
            if self.row_choice is not None or not current()[2]:
                self.source.setCurrentIndex(self.source.findData("row"))
        if len(self.scene_objects) > 1:
            self.source.addItem("Scene object", "scene")
            if self.scene_choice is not None or not current()[2]:
                self.source.setCurrentIndex(self.source.findData("scene"))
        self.reference = QtWidgets.QComboBox()
        self.reference.setMinimumContentsLength(12)
        self.reference.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.row_chain = QtWidgets.QComboBox()
        self.ref_chain = QtWidgets.QComboBox()
        self.highlight = QtWidgets.QCheckBox("Highlight differences in 3D")
        self.highlight.setChecked(True)
        self.table = QtWidgets.QTableWidget(0, 3, self)
        self.table.setHorizontalHeaderLabels(("Change", "Current row", "Target residue"))
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.status = QtWidgets.QLabel()
        form = QtWidgets.QFormLayout()
        form.addRow("Compare with", self.source)
        form.addRow("Target", self.reference)
        form.addRow("Current row chain", self.row_chain)
        form.addRow("Target chain", self.ref_chain)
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

        self.source.currentIndexChanged.connect(self._refresh_targets)
        self.reference.currentIndexChanged.connect(lambda: self._select_target())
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
        if self.snapshot != snapshot:
            self.snapshot = snapshot
            self._refresh_targets()
        elif self.row_overlay.finish():
            self._load_chains()
        elif self.changes and self.highlight.isChecked() and self.marker_state != self._marker_state():
            self._highlight_changes()

    def _refresh_targets(self):
        _, current, refs = self.snapshot
        source = self.source.currentData()
        if source == "row":
            items = ((key, f"{entry.display_name}  ·  Row {entry.row_number or entry.ordinal + 1}")
                     for key, entry in self.entries.items() if key != current)
            _show_targets(self.reference, items, self.row_choice, "Choose a CSV row…")
        elif source == "scene":
            members = self.scene.get(current, ())
            sole_current = members[0] if len(members) == 1 else None
            items = ((name, name) for name in self.scene_objects if name != sole_current)
            _show_targets(self.reference, items, self.scene_choice, "Choose a scene object…")
        else:
            preferred = getattr(self, "reference_choice", None)
            _show_targets(self.reference, refs, preferred)
        self._select_target(remember=False)

    def _select_target(self, *, remember=True):
        key = self.reference.currentData()
        source = self.source.currentData()
        if source == "row":
            if remember:
                self.row_choice = key
            self.row_overlay.select(self.entries.get(key))
        elif source == "scene":
            if remember:
                self.scene_choice = key
            self.row_overlay.select_scene(key or "")
        else:
            self.reference_choice = key
            self.row_overlay.clear()
        self._load_chains()

    def _load_chains(self):
        owner, _, _ = self.snapshot
        ref = self.reference.currentData() if self.source.currentData() == "reference" else self.row_overlay.structure
        previous_row, previous_ref = self.row_chain.currentData(), self.ref_chain.currentData()
        try:
            rows = protein_tracks(owner) if owner and ref else ()
            rows = tuple(track for track in rows if track.object != self.row_overlay.scene_source)
            refs = protein_tracks(ref) if rows else ()
            _show_chains(self.row_chain, rows, previous_row or (rows[0] if rows else None))
            _show_chains(self.ref_chain, refs, previous_ref or self.row_chain.currentData())
            self._show_changes()
        except Exception as error:
            self.changes = []
            self._highlight_changes()
            self.table.setRowCount(0)
            record_error(error)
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
        elif self.row_overlay.error:
            message = f"Could not load comparison structure · {self.row_overlay.error}"
        elif self.row_overlay.pending:
            message = "Loading comparison row…"
        elif self.reference.currentData() is None:
            message = {
                "row": "Choose another CSV row",
                "scene": "Choose a protein object from the scene",
                "reference": "Waiting for a loaded reference",
            }[self.source.currentData()]
        elif self.row_chain.count() == 0 or self.ref_chain.count() == 0:
            message = "Both structures need a protein chain"
        else:
            message = "Choose a protein chain on each side"
        with display_updates(cmd):
            if self.row_overlay.name and row is not None and reference is not None:
                if not self.row_overlay.align(row, reference):
                    message += " · Could not align chains in 3D"
            self._highlight_changes()
        self.status.setText(message)

    def _marker_state(self):
        owners = {(record.object, record.state) for _, left, right in self.changes
                  for record in (left, right) if record is not None}
        enabled = set(cmd.get_names("objects", enabled_only=1))
        return tuple((name, state, tuple(cmd.get_object_matrix(name, state) or ()))
                     for name, state in sorted(owners) if self.row_overlay.visible(name, enabled))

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
        self.row_overlay.clear()
