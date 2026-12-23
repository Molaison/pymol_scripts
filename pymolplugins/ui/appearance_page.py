"""Independent color and lighting pages for Structure views."""

from pymol.Qt import QtCore, QtWidgets

import traceback

from pymolplugins.residues import presentation
from pymolplugins.residues.panel import COLOR_CHOICES as RESIDUE_COLORS, ResidueColorControls
from pymolplugins.styles import registry
from pymolplugins.styles.presets import COLOR_CHOICES, LIGHTING_CHOICES, MACARON_VARIANTS


class AppearancePage(QtWidgets.QWidget):
    def __init__(self, kind, source, parent=None, selection=None, targets=None, refresh_objects=None, on_stale_target=None):
        super().__init__(parent)
        self.kind = kind
        self.source = source
        self.selection = selection or (lambda: "%" + self.source())
        self.targets = targets or (lambda: [self.source()] if self.source() else [])
        self.refresh_objects = refresh_objects
        self._on_stale_target = on_stale_target
        self._owned_snapshots = []
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 10, 6, 6)
        form = QtWidgets.QFormLayout()
        self.preset = QtWidgets.QComboBox()
        choices = COLOR_CHOICES + RESIDUE_COLORS if kind == "color" else LIGHTING_CHOICES
        for label, name in choices:
            self.preset.addItem(label, name)
        form.addRow("Palette" if kind == "color" else "Scene lighting", self.preset)
        self.variant = QtWidgets.QComboBox()
        for name in MACARON_VARIANTS:
            self.variant.addItem(name.title(), name)
        form.addRow("Macaron tone", self.variant)
        self.variant_label = form.labelForField(self.variant)
        layout.addLayout(form)
        self.residues = ResidueColorControls(self._residue_target, self) if kind == "color" else None
        if self.residues:
            layout.addWidget(self.residues)
        self.status = QtWidgets.QLabel()
        self.status.setAccessibleName("Style status")
        self.status.setTextFormat(QtCore.Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        if self.residues:
            self.residues.message.connect(self.status.setText)
        self.preset.currentIndexChanged.connect(self._preset_changed)
        self._preset_changed()
        buttons = QtWidgets.QHBoxLayout()
        self.copy = QtWidgets.QPushButton("Copy command")
        self.copy.clicked.connect(self._copy)
        self.apply_button = QtWidgets.QPushButton("Apply scene lighting" if kind == "lighting" else "Apply object color")
        self.apply_button.setProperty("role", "primary")
        self.apply_button.clicked.connect(self._apply)
        undo = QtWidgets.QPushButton("Undo last style")
        undo.setObjectName("appearance_undo")
        self.apply_button.setObjectName("appearance_apply")
        undo.clicked.connect(self._undo)
        buttons.addWidget(self.copy)
        buttons.addWidget(undo)
        buttons.addStretch(1)
        buttons.addWidget(self.apply_button)
        layout.addLayout(buttons)
        layout.addStretch(1)

    def _preset_changed(self):
        self.status.clear()
        show_variant = self.preset.currentData() == "macaron_palette"
        self.variant.setVisible(show_variant)
        self.variant_label.setVisible(show_variant)
        if self.residues:
            palette = self.preset.currentData()
            mode = palette[len("residue_"):] if palette.startswith("residue_") else ""
            enabled = mode in presentation.MODES
            self.residues.setVisible(enabled)
            if enabled:
                self.residues.set_mode(mode)
            else:
                self.residues.stop_preview()
        if hasattr(self, "apply_button"):
            self.refresh()

    def refresh(self):
        ready = bool(self.source())
        residue_ready = self._residue_target_ready()
        self.copy.setEnabled(ready and residue_ready)
        self.apply_button.setEnabled(ready and residue_ready)
        if self.residues:
            self.residues.refresh()

    def _uses_residues(self):
        return self.kind == "color" and self.preset.currentData().startswith("residue_")

    def _residue_target(self):
        return self.source() if len(self.targets()) == 1 else ""

    def _residue_target_ready(self):
        if not self._uses_residues():
            return True
        return len(self.targets()) == 1

    def _arguments(self):
        preset = self.preset.currentData()
        selection = "all" if self.kind == "lighting" else self.selection()
        variant = self.variant.currentData() if preset == "macaron_palette" else ""
        return preset, selection, variant

    def _copy(self):
        if self._uses_residues():
            if not self._residue_target_ready():
                self.status.setText("Residue palettes apply to one selected object. Select one object first.")
                return
            QtWidgets.QApplication.clipboard().setText(self.residues.command())
            self.status.setText("Command copied.")
            return
        preset, selection, variant = self._arguments()
        command = f"pp_style_apply {preset}, {selection}"
        if variant:
            command += f", variant={variant}"
        QtWidgets.QApplication.clipboard().setText(command)
        self.status.setText("Command copied.")

    def _color_targets_available(self):
        objects = set(registry.cmd.get_names("objects"))
        missing = [name for name in self.targets() if name not in objects]
        if not missing:
            return True
        callback = getattr(self, "_on_stale_target", None)
        if callback is not None:
            updated, auto_apply = callback(missing)
            if not updated:
                self.status.setText("No loaded object available. Load a structure, then click Refresh.")
                return False
            if auto_apply:
                return True
            target_desc = updated[0] if len(updated) == 1 else f"{len(updated)} objects"
            self.status.setText(
                f"Previous object '{missing[0]}' was removed. "
                f"Retargeted to {target_desc}; click Apply object color again."
            )
            return False
        if getattr(self, "refresh_objects", None):
            self.refresh_objects()
        message = f"Object '{missing[0]}' was removed. "
        if self.targets():
            message += "Check the color targets and click Apply object color again."
        else:
            message += "Choose a color target. After loading new objects, click Refresh."
        self.status.setText(message)
        return False

    def _apply(self):
        try:
            if self.kind == "color" and not self._color_targets_available():
                return
            if self._uses_residues():
                if not self._residue_target_ready():
                    self.status.setText("Residue palettes apply to one selected object. Select one object first.")
                    return
                snapshot = self.residues.apply()
                if snapshot is None:
                    self.status.setText(self.residues.status.text())
                    return
                self._owned_snapshots.append(int(snapshot))
            else:
                if self.residues:
                    self.residues.stop_preview()
                preset, selection, variant = self._arguments()
                snapshot = registry.pp_style_apply(preset, selection, variant=variant)
                if snapshot is not None:
                    self._owned_snapshots.append(int(snapshot))
        except Exception as error:
            self.status.setText(str(error))
            traceback.print_exc()
            return
        if self.kind == "lighting":
            target = "the whole scene"
        else:
            names = self.targets()
            target = self.source() if len(names) == 1 else f"{len(names)} objects"
        self.status.setText(f"{self.preset.currentText()} applied to {target}.")

    def _undo(self):
        active = {snapshot.snapshot_id for snapshot in registry._REGISTRY.snapshots}
        self._owned_snapshots = [value for value in self._owned_snapshots if value in active]
        if not self._owned_snapshots:
            self.status.setText("No style from this page to undo.")
            return
        try:
            value = self._owned_snapshots[-1]
            if self.residues:
                self.residues.stop_preview()
            registry.pp_style_revert(value)
        except Exception as error:
            self.status.setText(str(error))
            traceback.print_exc()
            return
        self._owned_snapshots.pop()
        if self.residues:
            self.residues.style_reverted(value)
        self.status.setText("Previous style restored.")
