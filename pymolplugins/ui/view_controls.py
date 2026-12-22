"""Shared visibility controls for the two pocket-cavity layers."""

from pymol import cmd
from pymol.Qt import QtCore, QtGui, QtWidgets

from .tokens import get_theme

ALL_INTERACTIONS_LABEL = "All interactions within pocket or interface"
ALL_INTERACTIONS_TIP = (
    "Show polar contacts, salt bridges and π stacking between all included residues, "
    "including neighbors on the same chain. Off shows only contacts across the two sides."
)


class InteractionNetworkMenu(QtWidgets.QMenu):
    """Select how far to extend the contacts shown by a pocket view."""

    changed = QtCore.Signal()

    def __init__(self, parent, network=0, backbone=False):
        super().__init__(parent)
        group_class = getattr(QtWidgets, "QActionGroup", None) or QtGui.QActionGroup
        self.depths = group_class(self)
        for depth, label in ((0, "Off"), (1, "1 step"), (2, "2 steps"), (3, "3 steps"),
                             ("all", "Full network")):
            action = self.addAction(label)
            self.depths.addAction(action)
            action.setData(depth)
            action.setCheckable(True)
            action.setChecked(depth == network)
        self.addSeparator()
        self.backbone = self.addAction("Propagate through backbone")
        self.backbone.setCheckable(True)
        self.backbone.setChecked(backbone)
        self.backbone.setToolTip("Off stops each path at a protein backbone atom.")
        self.setToolTipsVisible(True)
        self.triggered.connect(self._update_title)
        self._update_title()

    def arguments(self):
        return {"network": self.depths.checkedAction().data(), "backbone": self.backbone.isChecked()}

    def _update_title(self):
        active = self.depths.checkedAction()
        self.backbone.setEnabled(bool(active.data()))
        label = active.text()
        if active.data() and self.backbone.isChecked():
            label += " + backbone"
        self.setTitle("Interaction network · " + label)
        self.changed.emit()

    def button(self, *, compact=False):
        button = QtWidgets.QPushButton(self.parentWidget())
        button.setMenu(self)
        button.setToolTip("Follow contacts outward from the displayed interactions, one residue per step.")

        def update_label():
            label = self.title()
            if compact:
                label = label.replace("Interaction network", "Network").replace("Full network", "Full")
            button.setText(label)

        update_label()
        self.changed.connect(update_label)
        return button


class ViewLayers(QtWidgets.QWidget):
    """Shared layer options for the view window and saved review recipes."""

    def __init__(self, parent=None):
        super().__init__(parent)
        form = QtWidgets.QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        self.surface = QtWidgets.QCheckBox("Show surface")
        self.all_interactions = QtWidgets.QCheckBox(ALL_INTERACTIONS_LABEL)
        self.all_interactions.setToolTip(ALL_INTERACTIONS_TIP)
        self.network_menu = InteractionNetworkMenu(self)
        self.network_button = self.network_menu.button()
        self.transparency = QtWidgets.QSpinBox()
        self.transparency.setRange(0, 95)
        self.transparency.setValue(50)
        self.transparency.setSuffix("%")
        self.transparency.setEnabled(False)
        self.surface.toggled.connect(self.transparency.setEnabled)
        self.contacts_only = QtWidgets.QCheckBox("Interchain contacts only")
        self.cutoff = QtWidgets.QDoubleSpinBox()
        self.cutoff.setAccessibleName("Interchain contact distance")
        self.cutoff.setRange(0.01, 999.99)
        self.cutoff.setSingleStep(0.5)
        self.cutoff.setValue(5.0)
        self.cutoff.setSuffix(" Å")
        self.cutoff.setEnabled(False)
        self.contacts_only.toggled.connect(self.cutoff.setEnabled)
        detail = (
            "Show surface atoms within this distance of a heavy atom on another chain. "
            "Solvent and hydrogens are excluded."
        )
        self.contacts_only.setToolTip(detail)
        self.cutoff.setToolTip(detail)
        self.chain_hint = QtWidgets.QLabel(
            "Toggle individual chains in the PyMOL object list to inspect their contact surfaces."
        )
        self.chain_hint.setWordWrap(True)
        self.chain_hint.setProperty("role", "muted")
        self.chain_hint.hide()
        self.nucleic = QtWidgets.QCheckBox("Show DNA/RNA sticks")
        self.nucleic.setChecked(True)
        form.addRow(self.all_interactions)
        form.addRow(self.network_button)
        form.addRow(self.surface)
        form.addRow(self.contacts_only, self.cutoff)
        form.addRow("Surface transparency", self.transparency)
        form.addRow(self.chain_hint)
        form.addRow(self.nucleic)

    def set_view(self, view):
        by_chain = view == "chain_surface"
        self.setVisible(view in {"overview", "interface", "chain_surface"})
        self.chain_hint.setVisible(by_chain)
        self.all_interactions.setVisible(view == "interface")
        self.network_button.setVisible(view == "interface")
        self.contacts_only.setVisible(by_chain)
        self.cutoff.setVisible(by_chain)
        self.surface.setVisible(not by_chain)
        self.transparency.setEnabled(by_chain or self.surface.isChecked())
        self.surface.setText("Show interface surface" if view == "interface" else "Show surface")
        self.nucleic.setVisible(view == "overview")

    def arguments(self):
        options = {
            "surface": self.surface.isChecked(),
            "transparency": str(self.transparency.value() / 100),
            "nucleic": self.nucleic.isChecked(),
        }
        if not self.all_interactions.isHidden() and self.all_interactions.isChecked():
            options["all_interactions"] = True
        if not self.network_button.isHidden():
            options.update(self.network_menu.arguments())
        if not self.contacts_only.isHidden() and self.contacts_only.isChecked():
            options["cutoff"] = self.cutoff.value()
        return options


class CavityControls(QtWidgets.QWidget):
    def __init__(self, parent=None, *, on_toggle=None, compact=False):
        super().__init__(parent)
        self.checks, self.volumes, self.objects = {}, {}, {}
        self.on_toggle = on_toggle
        toggle = on_toggle or self._set_layer
        theme = get_theme()
        layout = QtWidgets.QGridLayout(self)
        layout.setContentsMargins(4, 0, 4, 0)
        layout.setVerticalSpacing(0 if compact else 2)
        if compact:
            layout.setHorizontalSpacing(6)
            layout.setColumnStretch(6, 1)
        else:
            layout.setColumnStretch(3, 1)
        layers = (
            ("recesses", "Cyan · Water-accessible recess", "Cyan recess", theme.viz_cavity_recess),
            ("enclosed", "Violet · Enclosed void", "Violet enclosed", theme.viz_cavity_enclosed),
        )
        for index, (kind, caption, short_caption, color) in enumerate(layers):
            dot = QtWidgets.QLabel("●")
            dot.setStyleSheet(f"color: {color};")
            check = QtWidgets.QCheckBox(short_caption if compact else caption)
            if compact:
                check.setToolTip(caption)
            check.setChecked(True)
            check.toggled.connect(lambda enabled, layer=kind: toggle(layer, enabled))
            volume = QtWidgets.QLabel("—")
            volume.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
            row = 0 if compact else index
            col_offset = index * 3 if compact else 0
            for column, widget in enumerate((dot, check, volume)):
                layout.addWidget(widget, row, col_offset + column)
            self.checks[kind], self.volumes[kind] = check, volume
        self.hide()

    def reset(self, visible):
        self.objects = {}
        for volume in self.volumes.values():
            volume.setText("—")
        self.setToolTip("")
        self.setVisible(visible)

    def show_result(self, rendered):
        self.objects = rendered.objects
        self.setToolTip(rendered.tooltip)
        for kind, check in self.checks.items():
            self.volumes[kind].setText(f"{rendered.volumes[kind]:.1f} Å³")
            if self.on_toggle is None:
                self._set_layer(kind, check.isChecked())
        self.setVisible(True)

    def _set_layer(self, kind, visible):
        name = self.objects.get(kind)
        if name and name in cmd.get_names("objects"):
            (cmd.enable if visible else cmd.disable)(name)
