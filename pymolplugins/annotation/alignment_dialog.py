"""Configure how Review places the current and subsequent candidates."""

from pymol.Qt import QtWidgets

from .review_alignment import ATOMS, METHODS, REGIONS, ReviewAlignment
from pymolplugins.core.diagnostics import record_error


def _choice(items, selected):
    combo = QtWidgets.QComboBox()
    for label, value in items:
        combo.addItem(label, value)
    combo.setCurrentIndex(max(0, combo.findData(selected)))
    return combo


class AlignmentDialog(QtWidgets.QDialog):
    def __init__(self, parent, targets, current, chains, options, summary):
        super().__init__(parent)
        self.setWindowTitle("Align candidates")
        self.setMinimumWidth(440)
        layout = QtWidgets.QVBoxLayout(self)
        self.form = QtWidgets.QFormLayout()
        self.form.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        layout.addLayout(self.form)
        self.destination = _choice(targets, current)
        saved = options or ReviewAlignment()
        self.region = _choice(REGIONS, saved.region)
        self.method = _choice(METHODS, saved.method)
        self.atoms = _choice(ATOMS, saved.atoms)
        self.chain = _choice([(c or "(blank)", c) for c in chains], saved.chain)
        self.radius = QtWidgets.QDoubleSpinBox()
        self.radius.setRange(1, 30)
        self.radius.setDecimals(1)
        self.radius.setSuffix(" Å")
        self.radius.setValue(saved.radius)
        self.mobile = QtWidgets.QLineEdit(saved.mobile)
        self.target = QtWidgets.QLineEdit(saved.target)
        self.target.setPlaceholderText("Same as candidate")
        self.track_defaults = QtWidgets.QCheckBox("Use settings from References")
        self.track_defaults.setChecked(options is None)
        self.form.addRow("Align to", self.destination)
        self.form.addRow("", self.track_defaults)
        for title, widget in (
            ("Region", self.region), ("Chain", self.chain), ("Contact distance", self.radius),
            ("Candidate", self.mobile), ("Target", self.target), ("Atoms", self.atoms),
            ("Method", self.method),
        ):
            self.form.addRow(title, widget)
        self.hint = QtWidgets.QLabel()
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        if summary:
            layout.addWidget(QtWidgets.QLabel("Current fit · " + summary))
        self.error = QtWidgets.QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        self.buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        self.buttons.button(QtWidgets.QDialogButtonBox.Ok).setText("Apply")
        self.buttons.accepted.connect(self._apply)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.destination.currentIndexChanged.connect(self._refresh)
        self.track_defaults.toggled.connect(self._refresh)
        self.region.currentIndexChanged.connect(self._change_region)
        self.method.currentIndexChanged.connect(self._refresh)
        self._refresh()

    def _change_region(self):
        ligand = self.region.currentData() == "ligand"
        self.atoms.setCurrentIndex(self.atoms.findData("heavy" if ligand else "ca"))
        self.mobile.clear()
        self.target.clear()
        if ligand and self.method.currentData() in ("align", "super"):
            self.method.setCurrentIndex(0)
        self._refresh()

    def _refresh(self):
        self.error.clear()
        destination = self.destination.currentData()
        track = destination.startswith("track:")
        self.track_defaults.setVisible(track)
        active = destination != "off" and not (track and self.track_defaults.isChecked())
        region = self.region.currentData()
        ligand = region == "ligand"
        for widget, visible in (
            (self.region, True), (self.chain, region == "chain"),
            (self.radius, region in ("interface", "protein", "pocket")),
            (self.mobile, region in ("motif", "pocket", "ligand")),
            (self.target, region in ("motif", "pocket", "ligand")),
            (self.atoms, True), (self.method, True),
        ):
            widget.setVisible(active and visible)
            self.form.labelForField(widget).setVisible(active and visible)
        self.atoms.setEnabled(not ligand)
        for method in ("align", "super"):
            self.method.model().item(self.method.findData(method)).setEnabled(not ligand)
        motif = region == "motif"
        self.mobile.setPlaceholderText("chain A and resi 12-18+42" if motif else "Optional · resn LIG")
        self.form.labelForField(self.mobile).setText("Candidate" if motif else "Candidate ligand")
        self.form.labelForField(self.target).setText("Target" if motif else "Target ligand")
        self._hint(active, region)
        self.adjustSize()

    def _hint(self, active, region):
        hints = {
            "rigid": ("Match one ligand by heavy-atom name and element." if region == "ligand"
                      else "Keep all sequence-matched pairs without outlier rejection."),
            "align": "Match by sequence and refine the fit by removing outliers.",
            "super": "Match by structure and refine the fit by removing outliers.",
            "fit": "Match identical atom identifiers, including residue and chain.",
            "pair_fit": "Pair atoms in PyMOL order. Both selections must have the same size.",
        }
        message = hints[self.method.currentData()] if active else ""
        if self.destination.findData("track:0") >= 0:
            message += " Other added references follow the candidate."
        self.hint.setText(message.strip())
        self.hint.setVisible(bool(message))

    def _apply(self):
        self.options = None
        destination = self.destination.currentData()
        if destination != "off" and not (destination.startswith("track:") and self.track_defaults.isChecked()):
            region = self.region.currentData()
            try:
                self.options = ReviewAlignment(
                    region=region, method=self.method.currentData(), atoms=self.atoms.currentData(),
                    chain=self.chain.currentData() if region == "chain" else "",
                    radius=self.radius.value(), mobile=self.mobile.text().strip(), target=self.target.text().strip(),
                )
            except ValueError as exc:
                record_error(exc)
                self.error.setText(str(exc))
                return
        self.accept()
