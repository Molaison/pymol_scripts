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

    def set_options(self, options):
        self.surface.setChecked(options.get("surface", False))
        self.nucleic.setChecked(options.get("nucleic", True))
        self.transparency.setValue(round(float(options.get("transparency", 0.5)) * 100))
        self.contacts_only.setChecked("cutoff" in options)
        self.cutoff.setValue(options.get("cutoff", 5.0))
        self.all_interactions.setChecked(options.get("all_interactions", False))
        set_network_options(self.network_menu, options)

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


def set_network_options(menu, options):
    depth = options.get("network", 0)
    for action in menu.depths.actions():
        if action.data() == depth:
            action.setChecked(True)
            break
    menu.backbone.setChecked(options.get("backbone", False))
    menu._update_title()


def view_combo(entries, label):
    combo = QtWidgets.QComboBox()
    combo.setAccessibleName(label)
    for title, value in entries:
        combo.addItem(title, value)
    return combo


def build_view_options(editor, layout):
    """Install the same structure controls in Scene View and Review."""
    editor.options = QtWidgets.QWidget()
    choices = QtWidgets.QFormLayout(editor.options)
    choices.setContentsMargins(0, 0, 0, 0)
    editor.mode = view_combo(
        (("Auto", "auto"), ("Protein–protein", "protein"), ("Protein–ligand", "ligand")),
        "Interface type",
    )
    editor.radius = view_combo((("4 Å", "4"), ("6 Å", "6")), "Contact distance")
    editor.scope = view_combo((("Nearby", "nearby"), ("Interacting", "interacting")), "Side chains")
    editor.first = view_combo((), "First chain")
    editor.second = view_combo((), "Second chain")
    for label, element in (("Interface type", editor.mode), ("Contact distance", editor.radius),
                           ("Side chains", editor.scope), ("First chain", editor.first),
                           ("Second chain", editor.second)):
        choices.addRow(label, element)
    layout.addWidget(editor.options)
    editor.layers = ViewLayers(editor)
    layout.addWidget(editor.layers)


def set_view_chains(editor, chains):
    for combo in (editor.first, editor.second):
        previous = combo.currentData()
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("Auto", "auto")
        for chain in chains:
            combo.addItem(chain or "(blank)", "chain:" + chain)
        combo.setCurrentIndex(max(0, combo.findData(previous)))
        combo.blockSignals(False)


def update_view_options(editor, key):
    editor.layers.set_view(key)
    editor.options.setVisible(key in ("interface", "mass"))
    form = editor.options.layout()
    for control in (editor.mode, editor.radius, editor.scope):
        control.setVisible(key == "interface")
        form.labelForField(control).setVisible(key == "interface")
    interface = key == "interface"
    mass = key == "mass"
    form.labelForField(editor.first).setText(
        "Target chain" if interface else "Partner chain" if mass else "First chain"
    )
    form.labelForField(editor.second).setText(
        "Partner chain" if interface else "Target chain" if mass else "Second chain"
    )
    allow_second = editor.mode.currentData() != "ligand" if interface else editor.first.currentData() != "auto"
    editor.second.setEnabled(allow_second)


def restore_view_options(editor, key, options):
    """Restore an applied layer after filling the available chains for this object."""
    target = options.get("target_chain", "auto")
    partner = options.get("binder_chain", "auto")
    first, second = (partner, target) if key == "mass" else (target, partner)
    for combo, value in ((editor.first, first), (editor.second, second),
                         (editor.mode, options.get("mode", "auto")),
                         (editor.radius, options.get("radius", "4")),
                         (editor.scope, options.get("scope", "nearby"))):
        combo.setCurrentIndex(max(0, combo.findData(value)))
    editor.layers.set_options(options)
    update_view_options(editor, key)


def view_command(editor, key, source):
    from pymolplugins.presentation.presets import show_preset_command

    return show_preset_command(key, source, **view_arguments(editor, key))


def view_arguments(editor, key):
    """Read the shared editor, mapping displayed chains to their command roles."""
    options = editor.layers.arguments()
    if key in ("mass", "interface"):
        first = editor.first.currentData()
        second = editor.second.currentData() if editor.second.isEnabled() else "auto"
        target, binder = (second, first) if key == "mass" else (first, second)
        options.update(target_chain=target, binder_chain=binder)
    if key == "interface":
        options.update(mode=editor.mode.currentData(), radius=editor.radius.currentData(),
                       scope=editor.scope.currentData())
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
        layout.setVerticalSpacing(2)
        layout.setColumnStretch(3, 1)
        layers = (
            ("recesses", "Cyan · Water-accessible recess", "Cyan recess", theme.viz_cavity_recess),
            ("enclosed", "Violet · Enclosed void", "Violet enclosed", theme.viz_cavity_enclosed),
        )
        for row, (kind, caption, short_caption, color) in enumerate(layers):
            dot = QtWidgets.QLabel("●")
            dot.setStyleSheet(f"color: {color};")
            check = QtWidgets.QCheckBox(short_caption if compact else caption)
            if compact:
                check.setToolTip(caption)
            check.setChecked(True)
            check.toggled.connect(lambda enabled, layer=kind: toggle(layer, enabled))
            volume = QtWidgets.QLabel("—")
            volume.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
            for column, widget in enumerate((dot, check, volume)):
                layout.addWidget(widget, row, column)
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

    def _set_layer(self, kind, visible):
        name = self.objects.get(kind)
        if name and name in cmd.get_names("objects"):
            (cmd.enable if visible else cmd.disable)(name)
