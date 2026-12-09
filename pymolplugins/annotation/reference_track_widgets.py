"""Reference track controls for the CSV Review toolbar."""

from ntpath import basename

from pymol.Qt import QtWidgets

from pymolplugins.ui.interactions import set_inline_validity
from pymolplugins.ui.panel_style import ErrorBanner

from .reference_track import parse_pdb_reference, validate_reference_track, validate_reference_tracks


class ReferenceTrackDialog(QtWidgets.QDialog):
    def __init__(self, parent, config, current, saved):
        super().__init__(parent)
        self.setWindowTitle("Edit reference" if config else "Add reference")
        self.resize(510, 0)
        self.config = config
        self.source = self._choice((
            ("PDB entry", "pdb"), ("CSV row", "row"), ("Structure file", "file"),
        ), config.get("source", "pdb"))
        self.row = QtWidgets.QComboBox()
        for entry in (current, saved):
            if entry is not None and self.row.findData(entry.id) < 0:
                self.row.addItem(entry.display_name, entry.id)
        if config.get("source") == "row" and self.row.findData(config["value"]) < 0:
            self.row.addItem(config["value"], config["value"])
        self.row.setCurrentIndex(max(0, self.row.findData(config.get("value"))))
        self.show_in_table = QtWidgets.QCheckBox("Show in candidate table")
        self.show_in_table.setChecked(config.get("show_in_table", True))
        self.show_in_table.setToolTip("The row remains available as a reference when hidden.")
        self.pdb = QtWidgets.QLineEdit(placeholderText="6FZN and resn 9UY")
        self.file = QtWidgets.QLineEdit()
        self.browse = QtWidgets.QPushButton("Browse…")
        self.browse.clicked.connect(self._browse)
        self.reference_selection = QtWidgets.QLineEdit(placeholderText="Entire imported structure")
        if config.get("source") == "pdb":
            value, selection = config["value"], config["selection"]
            self.pdb.setText(f"{value} and {selection}" if selection else value)
        else:
            self.reference_selection.setText(config.get("selection", ""))
            if config.get("source") == "file":
                self.file.setText(config.get("value", ""))
        self.row_selection = QtWidgets.QLineEdit(config.get("row_selection", ""))
        self.row_selection.setPlaceholderText("Automatic selection")
        self.mode = self._choice((
            ("Auto", "auto"), ("Protein Cα", "protein"), ("Ligand heavy-atom names", "ligand"),
        ), config.get("mode", "auto"))
        self.direction = self._choice((
            ("Row → reference", "row_to_reference"), ("Reference → row", "reference_to_row"),
        ), config.get("direction", "reference_to_row"))
        file_row = QtWidgets.QWidget()
        file_layout = QtWidgets.QHBoxLayout(file_row)
        file_layout.setContentsMargins(0, 0, 0, 0)
        file_layout.addWidget(self.file)
        file_layout.addWidget(self.browse)
        self.form = form = QtWidgets.QFormLayout(self)
        for label, widget in (
            ("Source", self.source), ("PDB ID and selector", self.pdb),
            ("Reference row", self.row), ("Structure file", file_row),
            ("Reference selection", self.reference_selection), ("Current row selection", self.row_selection),
            ("Alignment", self.mode), ("Direction", self.direction),
        ):
            form.addRow(label, widget)
        form.insertRow(3, self.show_in_table)
        self.source_widgets = {"pdb": self.pdb, "row": self.row, "file": file_row}
        self.error_banner = ErrorBanner(self)
        self.error_banner.label.setAccessibleName("Reference track error")
        form.addRow(self.error_banner)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        buttons.button(QtWidgets.QDialogButtonBox.Ok).setText("Apply")
        buttons.accepted.connect(self._apply)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.source.currentIndexChanged.connect(self._source_changed)
        self.pdb.textChanged.connect(self._on_input_changed)
        self.file.textChanged.connect(self._on_input_changed)
        self.row.currentIndexChanged.connect(self._on_input_changed)
        self._source_changed()

    @staticmethod
    def _choice(items, value):
        combo = QtWidgets.QComboBox()
        for label, data in items:
            combo.addItem(label, data)
        combo.setCurrentIndex(combo.findData(value))
        return combo

    def _on_input_changed(self, *_args):
        self.error_banner.clear()
        self._validate_inputs()

    def _validate_inputs(self):
        set_inline_validity(self.pdb, True)
        set_inline_validity(self.file, True)
        set_inline_validity(self.row, True)
        source = self.source.currentData()
        if source == "pdb":
            text = self.pdb.text().strip()
            if not text:
                set_inline_validity(self.pdb, False, "Enter a PDB ID or a selection such as 6FZN and resn 9UY")
            else:
                try:
                    parse_pdb_reference(text)
                except ValueError as err:
                    set_inline_validity(self.pdb, False, str(err))
        elif source == "file":
            if not self.file.text().strip():
                set_inline_validity(self.file, False, "Choose or enter a reference structure file path")
        elif source == "row":
            if not (self.row.currentData() or ""):
                set_inline_validity(self.row, False, "Choose a CSV row reference")

    def _source_changed(self):
        source = self.source.currentData()
        for key, widget in self.source_widgets.items():
            self._show_field(widget, source == key)
        self._show_field(self.reference_selection, source != "pdb")
        self._show_field(self.show_in_table, source == "row")
        self.error_banner.clear()
        self._validate_inputs()

    def _show_field(self, widget, visible):
        widget.setVisible(visible)
        label = self.form.labelForField(widget)
        if label is not None:
            label.setVisible(visible)

    def _browse(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Choose a reference structure", self.file.text(),
            "Structures (*.pdb *.cif *.mmcif *.sdf *.mol *.mol2 *.pdb.gz *.cif.gz);;All files (*)",
        )
        if path:
            self.file.setText(path)

    def _apply(self):
        source = self.source.currentData()
        try:
            selection = self.reference_selection.text()
            if source == "pdb":
                value, selection = parse_pdb_reference(self.pdb.text())
            elif source == "row":
                value = self.row.currentData() or ""
            else:
                value = self.file.text()
            config = {
                "source": source, "value": value, "selection": selection,
                "row_selection": self.row_selection.text(), "direction": self.direction.currentData(),
                "mode": self.mode.currentData(),
            }
            if self.config.get("color"):
                config["color"] = self.config["color"]
            if source == "row":
                config["show_in_table"] = self.show_in_table.isChecked()
            self.config = validate_reference_track(config)
        except ValueError as error:
            self._validate_inputs()
            self.error_banner.show_message(str(error))
            return
        self.error_banner.clear()
        self.accept()

class ReferenceTracksDialog(QtWidgets.QDialog):
    def __init__(self, parent, configs, current, entries):
        super().__init__(parent)
        self.setWindowTitle("References")
        self.resize(520, 280)
        self.configs = list(configs)
        self.current = current
        self.rows = {entry.id: entry for entry in entries}
        layout = QtWidgets.QVBoxLayout(self)
        self.references = QtWidgets.QListWidget()
        self.references.setAccessibleName("Reference structures")
        self.references.itemDoubleClicked.connect(self._edit)
        layout.addWidget(self.references)

        actions = QtWidgets.QHBoxLayout()
        add = QtWidgets.QPushButton("Add…")
        self.edit = QtWidgets.QPushButton("Edit…")
        self.remove = QtWidgets.QPushButton("Remove")
        for button, action in ((add, self._add), (self.edit, self._edit), (self.remove, self._remove)):
            button.clicked.connect(action)
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)
        self.error_banner = ErrorBanner(self)
        self.error_banner.label.setAccessibleName("References error")
        layout.addWidget(self.error_banner)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        buttons.button(QtWidgets.QDialogButtonBox.Ok).setText("Apply")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.references.currentRowChanged.connect(self._sync_buttons)
        self._refresh(0)

    def _sync_buttons(self):
        selected = self.references.currentRow() >= 0
        self.edit.setEnabled(selected)
        self.remove.setEnabled(selected)

    def _refresh(self, selected):
        self.references.clear()
        for config in self.configs:
            source, value = config["source"], config["value"]
            entry = self.rows.get(value) if source == "row" else None
            label = entry.display_name if entry is not None else basename(value) if source == "file" else value
            if config["selection"]:
                label += " · " + config["selection"]
            if config["direction"] == "row_to_reference":
                label += " · Row → reference"
            if not config.get("show_in_table", True):
                label += " · Hidden from candidates"
            item = QtWidgets.QListWidgetItem(label)
            item.setToolTip(value)
            self.references.addItem(item)
        self.references.setCurrentRow(min(selected, len(self.configs) - 1))
        self._sync_buttons()

    def _change(self, index):
        self.error_banner.clear()
        draft = self.configs.copy()
        config = draft[index] if index < len(draft) else {}
        saved = self.rows.get(config["value"]) if config.get("source") == "row" else None
        dialog = ReferenceTrackDialog(self, config, self.current, saved)
        while dialog.exec_() == QtWidgets.QDialog.Accepted:
            draft[index:index + 1] = [dialog.config]
            try:
                self.configs = validate_reference_tracks(self._sync_row_visibility(draft, dialog.config))
            except ValueError as error:
                dialog.error_banner.show_message(str(error))
                self.error_banner.show_message(str(error))
            else:
                self.error_banner.clear()
                self._refresh(index)
                return

    @staticmethod
    def _sync_row_visibility(configs, edited):
        if edited["source"] != "row":
            return configs
        configs = [dict(config) for config in configs]
        for config in configs:
            if config["source"] == "row" and config["value"] == edited["value"]:
                if edited.get("show_in_table", True):
                    config.pop("show_in_table", None)
                else:
                    config["show_in_table"] = False
        return configs

    def _add(self):
        self._change(len(self.configs))

    def _edit(self):
        row = self.references.currentRow()
        if row >= 0:
            self._change(row)

    def _remove(self):
        self.error_banner.clear()
        row = self.references.currentRow()
        if row >= 0:
            del self.configs[row]
            self._refresh(row)
