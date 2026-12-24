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


def install_surface_button(panel):
    """Add the Scene view surface layer to a new or hot-reloaded Review grid."""
    if "chain_surface" in panel.quick_view_buttons:
        return
    from pymolplugins.ui.view_controls import ViewLayers
    from .review_view_presets import QUICK_VIEWS

    button = QtWidgets.QToolButton(panel.quick_views)
    button.setText("Surface")
    button.setAccessibleName(QUICK_VIEWS["chain_surface"])
    button.setToolTip("Surface by chain · Use the arrow for contact distance and transparency.")
    button.setProperty("role", "view")
    button.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
    button.setCheckable(True)
    button.clicked.connect(lambda checked: panel._choose_quick_view("chain_surface", enabled=checked))
    menu = QtWidgets.QMenu(button)
    action = QtWidgets.QWidgetAction(menu)
    content = QtWidgets.QWidget(menu)
    layout = QtWidgets.QVBoxLayout(content)
    layers = panel.surface_layers = ViewLayers(content)
    layers.set_view("chain_surface")
    layout.addWidget(layers)
    apply = panel.surface_apply = QtWidgets.QPushButton("Apply surface", content)
    layout.addWidget(apply)
    action.setDefaultWidget(content)
    menu.addAction(action)

    def apply_surface():
        panel.surface_options = layers.arguments()
        menu.close()
        panel._choose_quick_view("chain_surface")

    apply.clicked.connect(apply_surface)
    button.setMenu(menu)
    button.setPopupMode(QtWidgets.QToolButton.MenuButtonPopup)
    grid = panel.quick_views.layout().itemAt(0).layout()
    grid.addWidget(button, grid.rowCount(), 0, 1, 2)
    panel.quick_view_buttons["chain_surface"] = button


def review_color_button(panel):
    button = QtWidgets.QToolButton(panel.quick_views)
    button.setText("Color…")
    button.setObjectName("review_view_color")
    button.setProperty("role", "view")
    button.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
    button.setToolTip("Choose colors and residue metrics for the current candidate.")
    button.clicked.connect(lambda: _open_review_colors(panel))
    return button


def _open_review_colors(panel):
    from pymol import cmd
    from .plugin import STATE
    from pymolplugins.host.show_presets import show_presets

    objects = cmd.get_object_list("%" + STATE.current_object) if STATE.current_object else []
    if not objects:
        return None
    panel.review_view_dialog.hide()
    return show_presets(tab="color", source=objects[0])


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
