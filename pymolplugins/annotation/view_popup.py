"""Native dropdown for the candidate review view controls."""

from pymol.Qt import QtWidgets


FOCUS_TARGETS = (
    ("None · Keep current camera", "none"),
    ("Auto · Follow View and commands", "auto"),
    ("Whole candidate", "structure"),
    ("Alignment region · including motif", "alignment"),
    ("Interface", "interface"),
    ("Protein–protein interface", "protein"),
    ("Ligand", "ligand"),
    ("Ligand pocket", "pocket"),
    ("Visible references", "reference"),
)


def fill_focus_targets(combo, mode, chains):
    """Keep a selected chain across rows even if it is missing on this row."""
    combo.clear()
    for title, key in FOCUS_TARGETS:
        combo.addItem(title, key)
    for chain in chains:
        combo.addItem(f"Chain {chain or '(blank)'}", "chain:" + chain)
    if mode.startswith("chain:") and combo.findData(mode) < 0:
        combo.addItem(f"Chain {mode[6:] or '(blank)'} (missing)", mode)
    combo.setCurrentIndex(max(0, combo.findData(mode)))


def _applied_options(panel):
    if hasattr(panel.quick_views, "options_by_view"):
        return panel.quick_views.options_by_view
    # A 0.30 panel can stay open through a toolbar upgrade.
    chain = panel._mass_chain
    return {
        "interface": dict(radius=panel._interface_radius, all_interactions=panel.all_interactions.isChecked(),
                          **panel.network_menu.arguments()),
        "mass": {"binder_chain": "auto" if chain is None else "chain:" + chain},
        "chain_surface": getattr(panel, "surface_options", None) or {},
    }


def review_options(panel, source):
    """Resolve saved chain choices independently for each candidate and reference."""
    from pymol import cmd

    options = _applied_options(panel)
    fields = ("target_chain", "binder_chain")
    if not any(values.get(field, "auto") != "auto" for values in options.values() for field in fields):
        return options
    choices = {"chain:" + chain for chain in cmd.get_chains(f"%{source} and polymer.protein")}
    resolved = {}
    for key, values in options.items():
        current = resolved[key] = values.copy()
        for field in fields:
            if field in current and current[field] not in choices:
                current[field] = "auto"
        if key == "mass" and current.get("binder_chain") == "auto":
            current["target_chain"] = "auto"
    return resolved


def _restore_legacy_controls(panel, options):
    """Restore the subset supported by a 0.30 rollback."""
    from pymolplugins.ui.view_controls import set_network_options

    binder = options.get("mass", {}).get("binder_chain", "auto")
    panel._mass_chain = None if binder == "auto" else binder.removeprefix("chain:")
    interface = options.get("interface", {})
    for radius, action in panel.interface_radius_actions.items():
        action.setChecked(radius == panel._interface_radius)
    panel.all_interactions.setChecked(interface.get("all_interactions", False))

    blocked = panel.network_menu.blockSignals(True)
    try:
        set_network_options(panel.network_menu, interface)
    finally:
        panel.network_menu.blockSignals(blocked)
    panel.surface_options = options.get("chain_surface", {})
    if hasattr(panel, "surface_layers"):
        layers = panel.surface_layers
        layers.contacts_only.setChecked("cutoff" in panel.surface_options)
        layers.cutoff.setValue(panel.surface_options.get("cutoff", 5.0))
        layers.transparency.setValue(round(float(panel.surface_options.get("transparency", 0.5)) * 100))


def rebuild_quick_views(panel):
    from .panel_layout import _quick_views

    old = panel.quick_views
    options = _applied_options(panel)
    selected = panel._selected_views()
    new = _quick_views(panel)
    panel.review_view_dialog.content_layout.replaceWidget(old, new)
    new.setEnabled(old.isEnabled())
    for key, button in panel.quick_view_buttons.items():
        button.setChecked(key in selected)
    if hasattr(new, "options_by_view"):
        new.options_by_view = options
    else:
        _restore_legacy_controls(panel, options)
    old.hide()
    old.deleteLater()


def _view_button(parent, text):
    button = QtWidgets.QToolButton(parent)
    button.setText(text)
    button.setProperty("role", "view")
    button.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
    return button


def _open_appearance(panel, tab):
    from pymol import cmd
    from .plugin import STATE
    from pymolplugins.host.show_presets import show_presets

    objects = cmd.get_object_list("%" + STATE.current_object) if STATE.current_object else []
    if objects:
        panel.review_view_dialog.hide()
        return show_presets(tab=tab, source=objects[0])


class ReviewPresetEditor(QtWidgets.QWidget):
    """Keep each layer's draft separate from the options applied across rows."""

    def __init__(self, panel, key, menu):
        super().__init__(menu)
        from pymolplugins.ui.interactions import install_wheel_guard
        from pymolplugins.ui.view_controls import build_view_options

        self.panel = panel
        self.key = key
        layout = QtWidgets.QVBoxLayout(self)
        build_view_options(self, layout)
        row = QtWidgets.QHBoxLayout()
        self.copy = QtWidgets.QPushButton("Copy command")
        self.copy.clicked.connect(self._copy)
        row.addWidget(self.copy)
        caption = panel.quick_view_buttons[key].text()
        self.apply = QtWidgets.QPushButton("Apply " + (caption if caption.isupper() else caption.lower()))
        self.apply.setProperty("role", "primary")
        self.apply.clicked.connect(self._apply)
        row.addWidget(self.apply)
        layout.addLayout(row)
        self.mode.currentIndexChanged.connect(self._update)
        self.first.currentIndexChanged.connect(self._update)
        menu.aboutToShow.connect(self._refresh)
        install_wheel_guard(self)
        self._update()

    def _update(self):
        from pymolplugins.ui.view_controls import update_view_options

        update_view_options(self, self.key)
        self.copy.setText("Copy command")

    def _refresh(self):
        from pymol import cmd
        from pymolplugins.ui.view_controls import restore_view_options, set_view_chains
        from .plugin import STATE

        source = STATE.current_object
        chains = cmd.get_chains(f"%{source} and polymer.protein") if source else ()
        set_view_chains(self, chains)
        options = self.panel.quick_views.options_by_view.get(self.key, {})
        restore_view_options(self, self.key, options)
        self.copy.setText("Copy command")

    def _copy(self):
        from pymolplugins.ui.view_controls import view_command
        from .plugin import STATE

        command = view_command(self, self.key, STATE.current_object)
        QtWidgets.QApplication.clipboard().setText(command)
        self.copy.setText("Copied")

    def _apply(self):
        from pymolplugins.ui.view_controls import view_arguments

        options = view_arguments(self, self.key)
        self.panel.quick_views.options_by_view[self.key] = options
        self.panel.quick_view_buttons[self.key].menu().close()
        self.panel._choose_quick_view(self.key, options.get("radius"))


def _preset_button(panel, key, title):
    captions = {"overview": "Overview", "interface": "Interface", "membrane": "Membrane",
                "chain_surface": "Surface"}
    button = _view_button(panel.quick_views, captions.get(key, title))
    panel.quick_view_buttons[key] = button
    button.setCheckable(True)
    button.setAccessibleName(title)
    button.setToolTip(f"{title} · Click to toggle this layer. Use the arrow for options and commands.")
    button.clicked.connect(lambda checked: panel._choose_quick_view(key, enabled=checked))
    menu = QtWidgets.QMenu(button)
    action = QtWidgets.QWidgetAction(menu)
    editor = ReviewPresetEditor(panel, key, menu)
    action.setDefaultWidget(editor)
    menu.addAction(action)
    button.setMenu(menu)
    button.setPopupMode(QtWidgets.QToolButton.MenuButtonPopup)
    return button


def build_quick_views(panel):
    from pymolplugins.presentation.registry import SHOW_PRESETS

    group = panel.quick_views = QtWidgets.QWidget(panel.review_view_dialog.content)
    group.options_by_view = {}
    panel.quick_view_buttons = {}
    layout = QtWidgets.QGridLayout(group)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(4)
    for index, (key, title) in enumerate(SHOW_PRESETS.items()):
        layout.addWidget(_preset_button(panel, key, title), index // 2, index % 2)
    undo = panel.view_undo = _view_button(group, "Undo view")
    undo.setToolTip("Remove all selected layers and return to the candidate's original view.")
    undo.clicked.connect(lambda: panel._choose_quick_view(""))
    undo.setEnabled(False)
    layout.addWidget(undo, len(SHOW_PRESETS) // 2, len(SHOW_PRESETS) % 2)
    row = layout.rowCount()
    for index, tab in enumerate(("color", "lighting")):
        button = _view_button(group, tab.title() + "…")
        button.setObjectName("review_view_" + tab)
        button.clicked.connect(lambda checked, page=tab: _open_appearance(panel, page))
        layout.addWidget(button, row, index)
        layout.setColumnStretch(index, 1)
    group.setEnabled(False)
    return group


class ReviewViewPopup(QtWidgets.QMenu):
    """A menu-shaped container for quick views and their layer controls."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("reviewViewPopup")
        self.setAccessibleName("Review view")
        self.setToolTipsVisible(True)

        content = self.content = QtWidgets.QWidget(self)
        content.setObjectName("reviewViewPopupContent")
        content.setMinimumWidth(480)
        self.content_layout = QtWidgets.QVBoxLayout(content)
        self.content_layout.setContentsMargins(6, 4, 6, 4)
        self.content_layout.setSpacing(4)

        action = self.widget_action = QtWidgets.QWidgetAction(self)
        action.setDefaultWidget(content)
        self.addAction(action)
