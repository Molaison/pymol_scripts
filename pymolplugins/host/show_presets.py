"""Modeless display presets for molecules already open in PyMOL."""

import sys

from pymol import cmd
from pymol.Qt import QtCore, QtWidgets

from pymolplugins.presentation.bundle_view import draw_candidate_cavity, prepare_candidate_cavity
from pymolplugins.ui.interactions import install_wheel_guard
from pymolplugins.ui.panel_style import ScopeBadge, apply_style
from pymolplugins.ui.view_controls import CavityControls, ViewLayers
from pymolplugins.ui.view_jobs import ViewJobs
from pymolplugins.presentation import (
    SHOW_PRESETS,
    CandidateCavity,
    MembraneNotice,
    SceneReconciler,
    draw_review_view,
    loaded_molecules,
    prepare_review_command,
    register_builtin_view_handlers,
    register_cavity_renderer,
    review_view_undoable,
    show_preset_command,
    undo_review_view,
)
from pymolplugins.scene import (
    ObjectPresentationState,
    SceneObject,
    SceneRegistry,
    SceneRole,
    molecule_identity,
)
from pymolplugins.ui.appearance_page import AppearancePage

_SHARED_SCENE = SceneRegistry()
_SHARED_RECONCILER = register_builtin_view_handlers(SceneReconciler(_SHARED_SCENE))


def shared_preset_engine():
    """Return the process-wide SceneRegistry and SceneReconciler for Structure views."""
    return _SHARED_SCENE, _SHARED_RECONCILER


def ensure_cavity_renderer():
    """Ensure the Layer 1 preset engine has the cavity compute/draw callbacks wired."""
    register_cavity_renderer(prepare_candidate_cavity, draw_candidate_cavity)


_dialog = None


def _combo(entries, label):
    combo = QtWidgets.QComboBox()
    combo.setAccessibleName(label)
    for title, value in entries:
        combo.addItem(title, value)
    return combo


def _model_selection(name):
    return 'model "%s"' % str(name).replace("\\", "\\\\").replace('"', '\\"')


def _objects_selection(names):
    return " or ".join(_model_selection(name) for name in names)


def _active_review_plugin():
    return sys.modules.get("pymolplugins.annotation.plugin")


def _active_review_reference_names():
    names = set()
    plugin = _active_review_plugin()
    if plugin is None:
        return names
    panel = getattr(plugin, "_panel", None)
    if panel is not None:
        for track in getattr(panel, "_reference_tracks", {}).values():
            if getattr(track, "name", None):
                names.add(track.name)
        fixed_fn = getattr(panel, "_fixed_reference_objects", None)
        if callable(fixed_fn):
            try:
                for item in fixed_fn():
                    if item and item[0]:
                        names.add(item[0])
            except Exception:
                pass
    return names


def _is_reference_object(name):
    return str(name).startswith("sa_reference_") or name in _active_review_reference_names()


def _resolve_candidate_object(candidate_object, names):
    if not candidate_object:
        return None
    if candidate_object in names:
        return candidate_object
    try:
        members = cmd.get_object_list("%" + candidate_object)
    except Exception:
        members = []
    return next((member for member in members if member in names), None)


def _active_review_candidate(names):
    plugin = _active_review_plugin()
    if plugin is None:
        return None
    state = getattr(plugin, "STATE", None)
    current = getattr(state, "current_object", None) if state is not None else None
    return _resolve_candidate_object(current, names)


class MultiObjectButton(QtWidgets.QToolButton):
    """A compact checkable object menu that resolves to one PyMOL selection."""

    changed = QtCore.pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._names = []
        self._checked = []
        self._cleared = False
        self.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        self.setMinimumWidth(180)
        self.setToolButtonStyle(QtCore.Qt.ToolButtonTextOnly)
        self.setMenu(QtWidgets.QMenu(self))
        self._sync_text()

    def set_objects(self, names, preferred=(), preserve_empty=False):
        self._names = list(dict.fromkeys(names))
        previous = [name for name in preferred if name in self._names]
        if not previous:
            previous = [name for name in self._checked if name in self._names]
        if not previous and not preserve_empty and self._names:
            previous = [self._names[0]]
        self._checked = previous
        self._cleared = bool(preserve_empty and not previous)
        self._rebuild_menu()
        self._sync_text()

    def was_cleared(self):
        return self._cleared

    def checked_objects(self):
        return [name for name in self._names if name in self._checked]

    def selection(self):
        return _objects_selection(self.checked_objects())

    def _rebuild_menu(self):
        menu = self.menu()
        menu.clear()
        for name in self._names:
            action = menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(name in self._checked)
            action.triggered.connect(lambda checked, value=name: self._toggle(value, checked))
        if self._names:
            menu.addSeparator()
            menu.addAction("Select all").triggered.connect(self._select_all)
            menu.addAction("Clear").triggered.connect(self._clear)

    def _toggle(self, name, checked):
        if checked and name not in self._checked:
            self._checked.append(name)
            self._cleared = False
        elif not checked and name in self._checked:
            self._checked.remove(name)
            self._cleared = not self._checked
        self._sync_text()
        self.changed.emit()

    def _select_all(self):
        self._checked = list(self._names)
        self._cleared = False
        self._rebuild_menu()
        self._sync_text()
        self.changed.emit()

    def _clear(self):
        self._checked = []
        self._cleared = True
        self._rebuild_menu()
        self._sync_text()
        self.changed.emit()

    def _sync_text(self):
        names = self.checked_objects()
        self.setText(names[0] if len(names) == 1 else f"{len(names)} objects")
        self.setToolTip("\n".join(names) if names else "Choose at least one object")


class ShowPresetsDialog(QtWidgets.QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("PymolPlugins · Change scene view")
        self.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        self.setModal(False)
        self.resize(560, 620)
        self.request = 0
        self._review_candidate = None
        self._scene, self._reconciler = shared_preset_engine()
        self._build()
        self.jobs = ViewJobs(self, self._is_current, self._prepare, self._draw)
        self.finished.connect(lambda _result: self.jobs.close())
        self.refresh_objects()

    def _set_scope_indicator(self, text: str, tone: str) -> None:
        if hasattr(self.scope_label, "set_scope"):
            self.scope_label.set_scope(text, tone)
        else:
            self.scope_label.setText(text)

    def _refresh_scope(self, *_):
        if self.tabs.currentIndex() == 2:
            self._set_scope_indicator("Whole scene · Applies to the whole scene", "scene")
        elif self.tabs.currentIndex() == 1:
            names = self.appearance_objects.checked_objects()
            text = (
                f"Color scope · Applies to {len(names)} object" + ("" if len(names) == 1 else "s")
                if names else "Color scope · Choose at least one object"
            )
            self._set_scope_indicator(text, "multi")
        else:
            target = self.objects.currentText()
            text = f"Object scope · Applies to {target}" if target else "Object scope · Choose a loaded object"
            self._set_scope_indicator(text, "object")

    def _build(self):
        layout = QtWidgets.QVBoxLayout(self)
        # Fixed-height scope switcher prevents vertical Layout Shift across tabs.
        self.scope_stack = QtWidgets.QStackedWidget(self)
        self.scope_stack.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)

        obj_page = QtWidgets.QWidget(self.scope_stack)
        obj_form = QtWidgets.QFormLayout(obj_page)
        obj_form.setContentsMargins(0, 0, 0, 0)
        self.objects = _combo((), "Object")
        self.objects.setMinimumContentsLength(16)
        self.objects.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        object_row = QtWidgets.QHBoxLayout()
        object_row.setContentsMargins(0, 0, 0, 0)
        object_row.addWidget(self.objects, 1)
        refresh = QtWidgets.QPushButton("Refresh")
        refresh.setAutoDefault(False)
        refresh.clicked.connect(self.refresh_objects)
        object_row.addWidget(refresh)
        self.object_row = QtWidgets.QWidget(obj_page)
        self.object_row.setLayout(object_row)
        obj_form.addRow("Object", self.object_row)
        self.object_label = obj_form.labelForField(self.object_row)

        color_page_header = QtWidgets.QWidget(self.scope_stack)
        color_form = QtWidgets.QFormLayout(color_page_header)
        color_form.setContentsMargins(0, 0, 0, 0)
        self.appearance_objects = MultiObjectButton(color_page_header)
        color_refresh = QtWidgets.QPushButton("Refresh")
        color_refresh.setAutoDefault(False)
        color_refresh.clicked.connect(self.refresh_objects)
        color_row = QtWidgets.QHBoxLayout()
        color_row.addWidget(self.appearance_objects, 1)
        color_row.addWidget(color_refresh)
        color_form.addRow("Color objects", color_row)
        self.appearance_label = color_form.labelForField(color_row)

        scene_page_header = QtWidgets.QWidget(self.scope_stack)
        scene_layout = QtWidgets.QHBoxLayout(scene_page_header)
        scene_layout.setContentsMargins(0, 0, 0, 0)
        scene_note = QtWidgets.QLabel("Global scene lighting and rendering parameters")
        scene_note.setProperty("role", "muted")
        scene_layout.addWidget(scene_note)
        scene_layout.addStretch(1)

        self.scope_stack.addWidget(obj_page)
        self.scope_stack.addWidget(color_page_header)
        self.scope_stack.addWidget(scene_page_header)
        layout.addWidget(self.scope_stack)

        scope_row = QtWidgets.QHBoxLayout()
        scope_row.setContentsMargins(0, 0, 0, 0)
        self.scope_label = ScopeBadge("", "object", self)
        self.scope_label.setWordWrap(True)
        scope_row.addWidget(self.scope_label, 0)
        scope_row.addStretch(1)
        self.follow_review = QtWidgets.QCheckBox("Follow Review candidate", self)
        self.follow_review.setObjectName("follow_review")
        self.follow_review.setChecked(False)
        self.follow_review.setToolTip("Automatically retarget this window when switching candidates in Review.")
        self.follow_review.toggled.connect(self._follow_review_toggled)
        scope_row.addWidget(self.follow_review, 0)
        layout.addLayout(scope_row)
        self.tabs = QtWidgets.QTabWidget(self)
        layout.addWidget(self.tabs)
        structure = QtWidgets.QWidget(self.tabs)
        self.tabs.addTab(structure, "Structure")
        self.color_page = AppearancePage(
            "color", self._appearance_target, self.tabs,
            selection=self._appearance_selection, targets=self._appearance_targets,
            refresh_objects=self.refresh_objects,
            on_stale_target=self._retarget_appearance_objects,
        )
        self.lighting_page = AppearancePage("lighting", self.objects.currentData, self.tabs)
        self.tabs.addTab(self.color_page, "Color")
        self.tabs.addTab(self.lighting_page, "Lighting")
        self.tabs.currentChanged.connect(self._tab_changed)
        layout = QtWidgets.QVBoxLayout(structure)
        form = QtWidgets.QFormLayout()
        self.preset = _combo(((title, key) for key, title in SHOW_PRESETS.items()), "Structure view")
        form.addRow("View", self.preset)
        layout.addLayout(form)
        self.options = QtWidgets.QWidget()
        choices = QtWidgets.QFormLayout(self.options)
        choices.setContentsMargins(0, 0, 0, 0)
        self.mode = _combo((("Auto", "auto"), ("Protein–protein", "protein"),
                            ("Protein–ligand", "ligand")), "Interface type")
        self.radius = _combo((("4 Å", "4"), ("6 Å", "6")), "Contact distance")
        self.scope = _combo((("Nearby", "nearby"), ("Interacting", "interacting")), "Side chains")
        self.first = _combo((), "First chain")
        self.second = _combo((), "Second chain")
        for label, element in (("Interface type", self.mode), ("Contact distance", self.radius),
                               ("Side chains", self.scope), ("First chain", self.first),
                               ("Second chain", self.second)):
            choices.addRow(label, element)
        layout.addWidget(self.options)
        self.layers = ViewLayers(self)
        layout.addWidget(self.layers)
        self.cavities = CavityControls(self)
        layout.addWidget(self.cavities)
        self.quick_view_status = QtWidgets.QLabel()
        self.quick_view_status.setWordWrap(True)
        self.quick_view_status.setTextFormat(QtCore.Qt.PlainText)
        layout.addWidget(self.quick_view_status)
        row = QtWidgets.QHBoxLayout()
        self.structure_undo = QtWidgets.QPushButton("Undo view")
        self.structure_undo.setObjectName("structure_undo")
        self.structure_undo.setToolTip("Remove the current View layers from this object; the camera is not restored.")
        self.structure_undo.clicked.connect(self._undo_view)
        self.copy = QtWidgets.QPushButton("Copy command")
        self.apply = QtWidgets.QPushButton("Apply to object")
        self.apply.setProperty("role", "primary")
        self.apply.clicked.connect(self.apply_preset)
        self.copy.clicked.connect(self.copy_command)
        row.addWidget(self.structure_undo)
        row.addWidget(self.copy)
        row.addStretch(1)
        row.addWidget(self.apply)
        layout.addLayout(row)
        self.objects.currentIndexChanged.connect(self._object_changed)
        self.appearance_objects.changed.connect(self._appearance_changed)
        self.preset.currentIndexChanged.connect(self._preset_changed)
        self.mode.currentIndexChanged.connect(self._update_options)
        self.first.currentIndexChanged.connect(self._update_options)
        apply_style(self, "showPresets")
        install_wheel_guard(self)
        self._tab_changed(self.tabs.currentIndex())

    def _appearance_target(self):
        names = self.appearance_objects.checked_objects()
        return names[0] if names else ""

    def _appearance_selection(self):
        return self.appearance_objects.selection()

    def _appearance_targets(self):
        return self.appearance_objects.checked_objects()

    def _appearance_changed(self):
        self._refresh_scope()
        self.color_page.refresh()

    def _tab_changed(self, index):
        stack = getattr(self, "scope_stack", None)
        if stack is not None:
            stack.setCurrentIndex(index if 0 <= index < stack.count() else 0)
        else:
            self.object_row.setVisible(index == 0)
            self.object_label.setVisible(index == 0)
            self.appearance_objects.setVisible(index == 1)
            self.appearance_label.setVisible(index == 1)
        self._refresh_scope()

    def _derived_names(self):
        return {obj.name for obj in self._scene.by_role(SceneRole.DERIVED)}

    def _is_following_review(self):
        checkbox = getattr(self, "follow_review", None)
        return bool(checkbox is not None and checkbox.isChecked())

    def _follow_review_toggled(self, checked):
        if not checked:
            return
        names = loaded_molecules(cmd, exclude=self._derived_names())
        target = _resolve_candidate_object(getattr(self, "_review_candidate", None), names) or _active_review_candidate(names)
        if target:
            self.refresh_objects(preferred_candidate=target, select_candidate=True)

    def _retarget_appearance_objects(self, _missing):
        following = self._is_following_review()
        self.refresh_objects(select_candidate=following)
        return self.appearance_objects.checked_objects(), following

    def sync_review_candidate(self, candidate_object, *, force=False):
        """Retarget this dialog to the active Review candidate when following Review."""
        self._review_candidate = candidate_object or None
        if not force and not self._is_following_review():
            return False
        names = loaded_molecules(cmd, exclude=self._derived_names())
        target = _resolve_candidate_object(candidate_object, names)
        self.refresh_objects(preferred_candidate=target, select_candidate=bool(target))
        return bool(target)

    def refresh_objects(self, _checked=False, *, source=None, preferred_candidate=None, select_candidate=False):
        previous = self.objects.currentData()
        self._scene.prune_missing(cmd)
        names = loaded_molecules(cmd, exclude=self._derived_names())
        if source is not None and source not in names:
            raise ValueError(f"The loaded object {source} is unavailable in Structure views.")
        enabled = set(cmd.get_names("objects", enabled_only=1))
        review_target = (
            _resolve_candidate_object(preferred_candidate, names)
            or _active_review_candidate(names)
            or _resolve_candidate_object(getattr(self, "_review_candidate", None), names)
        )
        following = self._is_following_review()
        non_reference = [name for name in names if not _is_reference_object(name)]
        fallback_pool = non_reference or names
        if source is not None:
            choice = source
        elif (select_candidate or following) and review_target in names:
            choice = review_target
        elif previous in names:
            choice = previous
        elif review_target in names:
            choice = review_target
        else:
            choice = next(
                (name for name in fallback_pool if name in enabled),
                fallback_pool[0] if fallback_pool else None,
            )
        retargeting = bool(
            (
                source is not None
                or select_candidate
                or (following and review_target and previous != review_target)
            )
            and choice
        )
        preserve_empty = False if retargeting else self.appearance_objects.was_cleared()
        if retargeting:
            appearance = [choice]
        elif preserve_empty:
            appearance = []
        else:
            existing_appearance = [name for name in self.appearance_objects.checked_objects() if name in names]
            appearance = existing_appearance or ([choice] if choice else [])
        self.objects.blockSignals(True)
        self.objects.clear()
        for name in names:
            self.objects.addItem(name, name)
        if choice is not None:
            self.objects.setCurrentIndex(self.objects.findData(choice))
        self.objects.blockSignals(False)
        self.appearance_objects.set_objects(names, appearance, preserve_empty=preserve_empty)
        if previous != self.objects.currentData():
            self._object_changed()
        self._refresh_scope()
        self._update_options()

    def _object_changed(self):
        source = self.objects.currentData()
        self._refresh_scope()
        self.jobs.cancel()
        chains = cmd.get_chains(f"%{source} and polymer.protein") if source else []
        for combo in (self.first, self.second):
            previous = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("Auto", "auto")
            for chain in chains:
                combo.addItem(chain or "(blank)", "chain:" + chain)
            combo.setCurrentIndex(max(0, combo.findData(previous)))
            combo.blockSignals(False)
        self._preset_changed()

    def _preset_changed(self):
        self.jobs.cancel()
        self.cavities.reset(False)
        self.quick_view_status.clear()
        self._update_options()

    def _update_options(self):
        key = self.preset.currentData()
        self.layers.set_view(key)
        self.options.setVisible(key in ("interface", "mass"))
        form = self.options.layout()
        for control in (self.mode, self.radius, self.scope):
            control.setVisible(key == "interface")
            form.labelForField(control).setVisible(key == "interface")
        interface = key == "interface"
        mass = key == "mass"
        form.labelForField(self.first).setText(
            "Target chain" if interface else "Partner chain" if mass else "First chain"
        )
        form.labelForField(self.second).setText(
            "Partner chain" if interface else "Target chain" if mass else "Second chain"
        )
        self.second.setEnabled(self.mode.currentData() != "ligand" if interface else self.first.currentData() != "auto")
        ready = bool(self.objects.currentData())
        current_target = self.objects.currentData()
        self.apply.setEnabled(ready)
        self.copy.setEnabled(ready)
        self.structure_undo.setEnabled(
            ready
            and (
                self._reconciler.has_snapshot(current_target)
                or review_view_undoable(cmd, current_target)
            )
        )
        self.color_page.refresh()
        self.lighting_page.refresh()
        if not ready:
            self.quick_view_status.setText("Load a structure in PyMOL, then click Refresh.")

    def command(self):
        key = self.preset.currentData()
        first = self.first.currentData()
        second = self.second.currentData() if self.second.isEnabled() else "auto"
        target, binder = (second, first) if key == "mass" else (first, second)
        return show_preset_command(key, self.objects.currentData(), self.mode.currentData(),
                                   self.radius.currentData(), self.scope.currentData(), target, binder,
                                   **self.layers.arguments())

    def copy_command(self):
        QtWidgets.QApplication.clipboard().setText(self.command())
        self.quick_view_status.setText("Command copied.")

    def _undo_view(self):
        source = self.objects.currentData()
        if not source:
            return
        self.jobs.cancel()
        self.cavities.reset(False)
        self.request += 1
        self._scene.prune_missing(cmd)
        if source in self._scene:
            self._reconciler.restore_object(cmd, source)
        undo_review_view(cmd, source)
        self.structure_undo.setEnabled(False)
        self.quick_view_status.setText(f"{self.preset.currentText()} view cleared for {source}.")

    def apply_preset(self):
        source = self.objects.currentData()
        loaded = set(cmd.get_names("objects"))
        if not source or source not in loaded:
            stale = source
            following = self._is_following_review()
            self.refresh_objects(select_candidate=following)
            source = self.objects.currentData()
            if not source or source not in set(cmd.get_names("objects")):
                self.quick_view_status.setText("No loaded object available. Load a structure, then click Refresh.")
                return
            if not following:
                if stale:
                    self.quick_view_status.setText(
                        f"Previous object '{stale}' was removed. Retargeted to {source}; click Apply to object again."
                    )
                else:
                    self.quick_view_status.setText(f"Retargeted to {source}; click Apply to object again.")
                return
        self.request += 1
        key = self.preset.currentData()
        source_id = molecule_identity(cmd, source, create=True)
        self.cavities.reset(key == "interface")
        self.jobs.start(
            (self.request, source, source_id),
            [(source, self.command())],
            title=SHOW_PRESETS[key],
            exclusive=True,
        )

    def _is_current(self, identity):
        req_id, source, saved_mol_id = identity
        if (req_id, source) != (self.request, self.objects.currentData()):
            return False
        if source not in cmd.get_names("objects"):
            return False
        if saved_mol_id is not None and molecule_identity(cmd, source, create=False) != saved_mol_id:
            return False
        return True

    def _prepare(self, owner, command):
        return prepare_review_command(command, cmd)

    def _draw(self, owner, source, action, draw, data, exclusive):
        if isinstance(data, MembraneNotice) and not data.placed:
            self.structure_undo.setEnabled(
                self._reconciler.has_snapshot(source) or review_view_undoable(cmd, source)
            )
            return data

        self._scene.prune_missing(cmd)
        if review_view_undoable(cmd, source):
            undo_review_view(cmd, source)
        self._scene.register(
            SceneObject(source, SceneRole.PRIMARY, owner="show_presets"),
            api=cmd,
        )
        view_id = self.preset.currentData()
        captured = []

        def run_draw():
            captured.append(draw(data))
            return None

        self._reconciler.reconcile_object(
            cmd,
            source,
            ObjectPresentationState(base_view_id=view_id),
            precomputed_view_draw=run_draw,
        )
        followup = captured[0] if captured else None
        if isinstance(followup, MembraneNotice):
            self.structure_undo.setEnabled(True)
            return followup
        if not isinstance(followup, CandidateCavity):
            self.structure_undo.setEnabled(True)
            message = followup if isinstance(followup, str) else f"{self.preset.currentText()} applied to {owner}."
            self.jobs.warnings.append(message)
            return
        try:
            compute, draw_cavity = prepare_candidate_cavity(cmd, followup)
        except Exception as error:
            self.jobs.warnings.append(f"{followup.title} skipped · {error}")
            return

        def show_cavity(result):
            before = set(cmd.get_names("objects"))
            rendered = draw_review_view(cmd, source, draw_candidate_cavity, draw_cavity, result)
            created = sorted(set(cmd.get_names("objects")) - before)
            if source in self._scene and created:
                self._reconciler.track_derived(cmd, source, created, tags=("cavity",))
            self.cavities.show_result(rendered)
            self.structure_undo.setEnabled(True)
            return "", rendered.tooltip

        self.jobs.start_cavity(followup.title, compute, show_cavity)

def show_presets(tab=None, source=None, palette=None, preset=None, *, follow_review=None):
    from pymol.gui import get_qtwindow

    if not isinstance(QtWidgets.QApplication.instance(), QtWidgets.QApplication):
        raise RuntimeError("Open the PyMOL Qt window, or pass a preset and object to pp_view.")
    global _dialog
    if _dialog is None:
        _dialog = ShowPresetsDialog(get_qtwindow())
        _dialog.finished.connect(_release_dialog)
    if follow_review is not None and hasattr(_dialog, "follow_review"):
        _dialog.follow_review.blockSignals(True)
        _dialog.follow_review.setChecked(bool(follow_review))
        _dialog.follow_review.blockSignals(False)
    if source is not None and follow_review:
        _dialog._review_candidate = source
    _dialog.refresh_objects(source=source)
    if tab is not None:
        _dialog.tabs.setCurrentIndex({"structure": 0, "color": 1, "lighting": 2}[tab])
    if preset is not None:
        _dialog.preset.setCurrentIndex(_dialog.preset.findData(preset))
    if palette is not None:
        control = _dialog.color_page.preset
        control.setCurrentIndex(control.findData(palette))
    _dialog.show()
    _dialog.raise_()
    _dialog.activateWindow()
    return _dialog


def _release_dialog(_result):
    global _dialog
    _dialog = None


from pymolplugins.core.ui_actions import register_ui_action as _register_ui_action

_register_ui_action("show_presets", show_presets)
