"""Color controls for the model and configured references in a Review dataset."""

from pymol import cmd
from pymol.Qt import QtGui, QtWidgets
from ntpath import basename

from .panel_style import apply_style
from .view_colors import normalize_view_color, validate_view_colors
from pymolplugins.core.diagnostics import record_error


def choose_structure_colors(parent, colors, fixed_labels, tracks, entries):
    """Edit a draft shared by View and References without changing the scene."""
    rows = [(("model", ""), "Model", colors.get("model", ""))]
    fixed = colors.get("fixed", {})
    for i, label in enumerate(fixed_labels, 1):
        rows.append((("fixed", label), f"Reference {i} · {label}", fixed.get(label, "")))
    for i, config in enumerate(tracks):
        value = config["value"]
        entry = entries.get(value) if config["source"] == "row" else None
        label = entry.display_name if entry else basename(value)
        rows.append((("track", i), f"Reference {len(rows)} · {label}", config.get("color", "")))
    dialog = StructureColorsDialog(parent, rows)
    if dialog.exec_() != QtWidgets.QDialog.Accepted:
        return colors, tracks
    updated = validate_view_colors({
        "model": dialog.colors["model", ""],
        "fixed": {key: value for (kind, key), value in dialog.colors.items() if kind == "fixed"},
    })
    updated_tracks = [dict(config) for config in tracks]
    for i, config in enumerate(updated_tracks):
        color = dialog.colors["track", i]
        if color:
            config["color"] = color
        else:
            config.pop("color", None)
    return updated, updated_tracks


class StructureColorsDialog(QtWidgets.QDialog):
    def __init__(self, parent, rows):
        super().__init__(parent)
        self.setWindowTitle("Fixed structure colors")
        self.inputs = {}
        self.colors = {}
        names = sorted({name for name, _ in cmd.get_color_indices() if not name.startswith("_")})
        content = QtWidgets.QWidget()
        grid = QtWidgets.QGridLayout(content)
        grid.setColumnStretch(1, 1)
        for index, (key, label, value) in enumerate(rows):
            control = QtWidgets.QComboBox()
            control.setEditable(True)
            control.setInsertPolicy(QtWidgets.QComboBox.NoInsert)
            control.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
            control.setMinimumContentsLength(14)
            control.addItems(["Automatic", *names])
            control.setCurrentText("#" + value[2:] if value.startswith("0x") else value or "Automatic")
            control.lineEdit().setPlaceholderText("PyMOL color name or #RRGGBB")
            self.inputs[key] = control
            pick = QtWidgets.QToolButton()
            pick.setText("Pick…")
            pick.clicked.connect(lambda _=False, combo=control: self._pick(combo))
            caption = QtWidgets.QLabel(label)
            caption.setWordWrap(True)
            caption.setToolTip(label)
            caption.setMinimumWidth(195)
            caption.setMaximumWidth(240)
            grid.addWidget(caption, index, 0)
            grid.addWidget(control, index, 1)
            grid.addWidget(pick, index, 2)

        layout = QtWidgets.QVBoxLayout(self)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        layout.addWidget(scroll)
        self.status = QtWidgets.QLabel()
        self.status.setWordWrap(True)
        self.status.hide()
        layout.addWidget(self.status)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        buttons.button(QtWidgets.QDialogButtonBox.Ok).setText("Apply")
        buttons.accepted.connect(self._apply)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.resize(620, min(530, 110 + 40 * len(rows)))
        apply_style(self, "fixedStructureColors")

    @staticmethod
    def _text(control):
        value = control.currentText().strip()
        return "" if value == "Automatic" else value

    def _pick(self, control):
        initial = QtGui.QColor()
        try:
            value = normalize_view_color(self._text(control))
            if value and cmd.get_color_index(value) >= 0:
                initial = QtGui.QColor.fromRgbF(*cmd.get_color_tuple(value))
        except ValueError:
            pass
        selected = QtWidgets.QColorDialog.getColor(initial, self, "Structure color")
        if selected.isValid():
            control.setCurrentText(selected.name())

    def _apply(self):
        result = {}
        for key, control in self.inputs.items():
            try:
                color = normalize_view_color(self._text(control))
                if color and cmd.get_color_index(color) < 0:
                    raise ValueError(f"Unknown PyMOL color: {color}")
            except ValueError as error:
                record_error()
                self.status.setText(str(error))
                self.status.show()
                control.setFocus()
                return
            result[key] = color
        self.colors = result
        self.accept()
