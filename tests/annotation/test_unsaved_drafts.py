"""Unit tests for unsaved draft tracking, table/status markers, and lifecycle/export guards."""

from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from pymolplugins.annotation.annotation_store import AnnotationStore
from pymolplugins.annotation.review_config import default_fields


class _DummySignal:
    def __init__(self):
        self.emissions = []

    def emit(self, *args):
        self.emissions.append(args)

    def connect(self, _slot):
        pass


class _DummyIndex:
    def __init__(self, row: int, column: int):
        self._row = row
        self._column = column

    def isValid(self) -> bool:
        return self._row >= 0 and self._column >= 0

    def row(self) -> int:
        return self._row

    def column(self) -> int:
        return self._column


class _DummyAbstractTableModel:
    def __init__(self, parent=None):
        self.parent = parent
        self.dataChanged = _DummySignal()
        self.annotationsChanged = _DummySignal()
        self.layoutAboutToBeChanged = _DummySignal()
        self.layoutChanged = _DummySignal()

    def beginResetModel(self):
        pass

    def endResetModel(self):
        pass

    def index(self, row: int, column: int):
        return _DummyIndex(row, column)

    def flags(self, _index):
        return 0


class _DummyWidget:
    def __init__(self, *args, **kwargs):
        pass


class _DummyColor:
    def __init__(self, value: str):
        self.value = value

    def name(self) -> str:
        return self.value

    def __eq__(self, other) -> bool:
        return isinstance(other, _DummyColor) and self.value == other.value

    def __repr__(self) -> str:
        return f"_DummyColor({self.value!r})"


class _FakeMessageBox:
    Warning = 1
    AcceptRole = 10
    ActionRole = 11
    DestructiveRole = 12
    RejectRole = 13

    next_choice_text = "Cancel"
    instances: list["_FakeMessageBox"] = []

    def __init__(self, parent=None):
        self.parent = parent
        self.title = ""
        self.icon = None
        self.text = ""
        self.informative_text = ""
        self.buttons: list[tuple[object, str, int]] = []
        self.default_button = None
        self.escape_button = None
        self._clicked = None
        self.__class__.instances.append(self)

    def setWindowTitle(self, title: str):
        self.title = title

    def setIcon(self, icon):
        self.icon = icon

    def setText(self, text: str):
        self.text = text

    def setInformativeText(self, text: str):
        self.informative_text = text

    def addButton(self, text: str, role: int):
        btn = types.SimpleNamespace(text=text, role=role)
        self.buttons.append((btn, text, role))
        return btn

    def setDefaultButton(self, btn):
        self.default_button = btn

    def setEscapeButton(self, btn):
        self.escape_button = btn

    def exec_(self):
        for btn, text, _role in self.buttons:
            if text == self.__class__.next_choice_text:
                self._clicked = btn
                return 0
        self._clicked = None
        return 0

    def clickedButton(self):
        return self._clicked


class _FakeLabel:
    def __init__(self):
        self._text = ""
        self._tooltip = ""
        self.transients = []

    def setText(self, text: str):
        self._text = text

    def text(self) -> str:
        return self._text

    def clear(self):
        self._text = ""

    def setToolTip(self, tip: str):
        self._tooltip = tip

    def setVisible(self, _visible: bool):
        pass

    def set_transient(self, text: str):
        self.transients.append(text)
        self._text = text


class _FakeEvent:
    def __init__(self):
        self.ignored = False

    def ignore(self):
        self.ignored = True


class _FakeCmd:
    def __init__(self):
        self.extensions = {}
        self.keyword = {}

    def extend(self, name, callback):
        self.extensions[name] = callback
        self.keyword[name] = [callback, 0, 0, ",", 0]

    def get_names(self, *_args, **_kwargs):
        return []


def _install_fake_pymol():
    saved = {}
    for mod_name in ("pymol", "pymol.Qt", "pymol.cmd", "numpy"):
        if mod_name in sys.modules:
            saved[mod_name] = sys.modules[mod_name]

    if "numpy" not in sys.modules:
        try:
            importlib.import_module("numpy")
        except ModuleNotFoundError:
            sys.modules["numpy"] = types.ModuleType("numpy")

    class _FakeQt:
        DisplayRole = 0
        DecorationRole = 1
        ToolTipRole = 3
        ForegroundRole = 9
        UserRole = 256
        Horizontal = 1
        Vertical = 2
        ItemIsSelectable = 1
        ShiftModifier = 1
        ControlModifier = 2
        ItemDataRole = types.SimpleNamespace(
            DisplayRole=0,
            DecorationRole=1,
            ToolTipRole=3,
            ForegroundRole=9,
            UserRole=256,
        )
        Orientation = types.SimpleNamespace(Horizontal=1, Vertical=2)

        def __getattr__(self, name: str):
            return hash(name) & 0xFFFF

    qt_core = types.SimpleNamespace(
        QAbstractTableModel=_DummyAbstractTableModel,
        QTimer=_DummyWidget,
        QObject=_DummyWidget,
        QModelIndex=lambda: _DummyIndex(-1, -1),
        Signal=lambda *args, **kwargs: _DummySignal(),
        Qt=_FakeQt(),
    )
    qt_gui = types.SimpleNamespace(
        QColor=_DummyColor,
        QKeySequence=types.SimpleNamespace(Save="Save", NativeText=0),
    )
    class _FakeQtWidgets:
        QApplication = types.SimpleNamespace(
            instance=staticmethod(lambda: None),
            activeWindow=staticmethod(lambda: None),
            keyboardModifiers=staticmethod(lambda: 0),
        )
        QMessageBox = _FakeMessageBox
        QFileDialog = types.SimpleNamespace(getSaveFileName=staticmethod(lambda *a, **k: ("", "")))
        QInputDialog = types.SimpleNamespace(getItem=staticmethod(lambda *a, **k: ("", False)))

        def __getattr__(self, _name: str):
            return _DummyWidget

    qt_widgets = _FakeQtWidgets()

    qt_pkg = types.ModuleType("pymol.Qt")
    qt_pkg.QtCore = qt_core
    qt_pkg.QtGui = qt_gui
    qt_pkg.QtWidgets = qt_widgets

    pymol_pkg = types.ModuleType("pymol")
    pymol_pkg.cmd = _FakeCmd()
    pymol_pkg.Qt = qt_pkg

    sys.modules["pymol"] = pymol_pkg
    sys.modules["pymol.Qt"] = qt_pkg
    sys.modules["pymol.cmd"] = pymol_pkg.cmd
    return saved


def _restore_pymol(saved):
    for mod_name in ("pymol", "pymol.Qt", "pymol.cmd", "numpy"):
        if mod_name in saved:
            sys.modules[mod_name] = saved[mod_name]
        else:
            sys.modules.pop(mod_name, None)


class UnsavedDraftsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved_pymol = _install_fake_pymol()
        # Reload modules against fake pymol.Qt so classes inherit our test doubles cleanly.
        for name in (
            "pymolplugins.annotation.review_widgets",
            "pymolplugins.annotation.review_controller",
            "pymolplugins.annotation.plugin",
        ):
            sys.modules.pop(name, None)
        cls.plugin = importlib.import_module("pymolplugins.annotation.plugin")
        cls.rc_mod = importlib.import_module("pymolplugins.annotation.review_controller")
        cls.light_theme = importlib.import_module("pymolplugins.ui.tokens").LIGHT_THEME

    @classmethod
    def tearDownClass(cls):
        for name in (
            "pymolplugins.annotation.review_widgets",
            "pymolplugins.annotation.review_controller",
            "pymolplugins.annotation.plugin",
        ):
            sys.modules.pop(name, None)
        _restore_pymol(cls._saved_pymol)

    def setUp(self):
        self._prev_state = self.plugin.STATE
        _FakeMessageBox.instances.clear()
        _FakeMessageBox.next_choice_text = "Cancel"

    def tearDown(self):
        self.plugin.STATE = self._prev_state

    def _make_controller(self, store, entries, *, fields=None, active_targets=(), dirty_updates=None):
        fields = fields or default_fields("quality", ["Good", "Bad"])
        state = self.plugin.AnnotatorState(
            source_mode="csv",
            files=[e.source_path for e in entries],
            entries=list(entries),
            all_entries=list(entries),
            index=0,
            annotation_fields=fields,
            label_name=fields[0]["name"],
        )
        state.row_annotation_store = store
        self.plugin.STATE = state

        errors = []
        status_label = _FakeLabel()
        position_label = _FakeLabel()
        model = self.plugin._DatasetTableModel()
        model.set_active(entries, (), "csv", fields[0]["name"], {})

        panel = types.SimpleNamespace(
            _csv_task_id="",
            _csv_task_kind="",
            _pending_navigation=None,
            _filter_empty=False,
            _dataset_model=model,
            _dataset_table_signature=("csv", tuple(e.id for e in entries)),
            _entry_id_to_active_index={e.id: idx for idx, e in enumerate(entries)},
            _entries_by_id={e.id: e for e in entries},
            _table_annotation_revision=None,
            _last_position_counts=(0, 0),
            status_label=status_label,
            position_label=position_label,
            draft_label=_FakeLabel(),
            selection_label=_FakeLabel(),
            auto_advance_cb=types.SimpleNamespace(isChecked=lambda: False),
            annotation_options_menu=types.SimpleNamespace(
                addAction=lambda _text: types.SimpleNamespace(
                    setCheckable=lambda _v: None,
                    setChecked=lambda _v: None,
                    setEnabled=lambda _v: None,
                    triggered=_DummySignal(),
                )
            ),
            comparison=types.SimpleNamespace(update_selection=lambda _t: None),
            _show_error=lambda msg: errors.append(msg),
            _sync_to_state=lambda **kwargs: None,
            _schedule_state_save=lambda: None,
            _refresh_status=lambda: panel._refresh_unsaved_indicator(),
            _review_labeled_rows=lambda: None,
        )

        # Build ReviewController without attaching real Qt selection signals
        controller = object.__new__(self.rc_mod.ReviewController)
        controller.panel = panel
        controller.owner = self.plugin
        controller.form_signature = None
        controller.form_targets = tuple(active_targets)
        controller.draft_store = store
        controller.drafts = {}
        controller.pending = None
        controller.selection = types.SimpleNamespace(ids=tuple(active_targets), revision=0)
        controller.scores = types.SimpleNamespace(refresh=lambda _n=1: None, close=lambda: None)

        dirty_dict = dict(dirty_updates or {})
        form = types.SimpleNamespace(
            fields=fields,
            dirty=set(dirty_dict.keys()),
            hint_label=_FakeLabel(),
            save_button=types.SimpleNamespace(setText=lambda _t: None, setEnabled=lambda _e: None),
            target_label=_FakeLabel(),
            setEnabled=lambda _e: None,
            can_save=lambda: bool(form.dirty),
            clearing_choices=lambda: False,
            required_missing=lambda: [],
            update_choice_hints=lambda _is_current: None,
            updates=lambda: {k: dirty_dict[k] for k in form.dirty if k in dirty_dict},
            load_annotations=lambda common, mixed=(), drafts=None, required_filled=None: None,
        )
        controller.form = form
        panel.review = controller
        panel._refresh_unsaved_indicator = lambda: self.plugin.StructureAnnotatorPanel._refresh_unsaved_indicator(panel)
        panel._export_title = lambda title: self.plugin.StructureAnnotatorPanel._export_title(panel, title)
        return controller, panel, errors, model

    def _entry(self, entry_id: str, name: str, ordinal: int = 0):
        return self.plugin.AnnotationEntry(
            id=entry_id,
            ordinal=ordinal,
            display_name=name,
            source_path=f"/tmp/{name}",
            source_kind="csv",
            row_number=ordinal + 1,
        )

    # ------------------------------------------------------------------
    # Requirement 1: Unified draft tracking and save_all_drafts
    # ------------------------------------------------------------------

    def test_unsaved_entry_ids_combines_stashed_and_active_dirty_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = AnnotationStore(Path(tmp) / "ann.jsonl")
            entries = [self._entry("e1", "c1.pdb", 0), self._entry("e2", "c2.pdb", 1), self._entry("e3", "c3.pdb", 2)]
            ctrl, _panel, _errors, _model = self._make_controller(store, entries)

            self.assertEqual(ctrl.unsaved_entry_ids(), frozenset())
            self.assertFalse(ctrl.has_unsaved_drafts())

            # Stashed single- and multi-target drafts
            ctrl.drafts[frozenset({"e1"})] = {"notes": "draft note"}
            ctrl.drafts[frozenset({"e2", "e3"})] = {"quality": "Good"}
            self.assertEqual(ctrl.unsaved_entry_ids(), frozenset({"e1", "e2", "e3"}))
            self.assertTrue(ctrl.has_unsaved_drafts())

            # Empty stashed dict is ignored
            ctrl.drafts.clear()
            ctrl.drafts[frozenset({"e1"})] = {}
            self.assertFalse(ctrl.has_unsaved_drafts())

            # Active form dirty target is included
            ctrl.form_targets = ("e2",)
            ctrl.form.dirty.add("notes")
            self.assertEqual(ctrl.unsaved_entry_ids(), frozenset({"e2"}))
            self.assertTrue(ctrl.has_unsaved_drafts())

    def test_save_all_drafts_commits_single_and_multi_target_drafts(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = AnnotationStore(Path(tmp) / "ann.jsonl")
            entries = [self._entry("e1", "c1.pdb", 0), self._entry("e2", "c2.pdb", 1), self._entry("e3", "c3.pdb", 2)]
            ctrl, panel, errors, model = self._make_controller(
                store, entries, active_targets=("e3",), dirty_updates={"quality": "Bad", "notes": "active draft"}
            )
            ctrl.drafts[frozenset({"e1"})] = {"quality": "Good", "notes": "first"}
            ctrl.drafts[frozenset({"e2", "e3"})] = {"quality": "Good"}

            ok = ctrl.save_all_drafts()
            self.assertTrue(ok)
            self.assertEqual(errors, [])
            self.assertFalse(ctrl.has_unsaved_drafts())
            self.assertEqual(ctrl.drafts, {})
            self.assertEqual(ctrl.form.dirty, set())

            self.assertEqual(store.annotations_for("e1"), {"quality": "Good", "notes": "first"})
            self.assertEqual(store.annotations_for("e2"), {"quality": "Good"})
            # Active draft on e3 applied after stashed multi-target draft
            self.assertEqual(store.annotations_for("e3"), {"quality": "Bad", "notes": "active draft"})
            self.assertEqual(self.plugin.STATE.annotated_entry_ids, {"e1", "e2", "e3"})
            self.assertEqual(model._draft_entry_ids, frozenset())

    def test_save_all_drafts_reports_validation_error_without_partial_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = AnnotationStore(Path(tmp) / "ann.jsonl")
            entries = [self._entry("e1", "c1.pdb", 0), self._entry("e2", "c2.pdb", 1)]
            ctrl, _panel, errors, _model = self._make_controller(store, entries)
            # e1 is valid, e2 has only optional note (missing required 'quality')
            ctrl.drafts[frozenset({"e1"})] = {"quality": "Good"}
            ctrl.drafts[frozenset({"e2"})] = {"notes": "missing quality"}

            ok = ctrl.save_all_drafts()
            self.assertFalse(ok)
            self.assertEqual(len(errors), 1)
            self.assertIn("required", errors[0].lower())
            # No partial writes occurred
            self.assertEqual(store.annotations_for("e1"), {})
            self.assertEqual(store.annotations_for("e2"), {})
            # Both drafts remain intact
            self.assertEqual(ctrl.unsaved_entry_ids(), frozenset({"e1", "e2"}))

    def test_refresh_preserves_drafts_when_store_changes_without_discard(self):
        with tempfile.TemporaryDirectory() as tmp:
            store_a = AnnotationStore(Path(tmp) / "a.jsonl")
            store_b = AnnotationStore(Path(tmp) / "b.jsonl")
            entries = [self._entry("e1", "c1.pdb", 0), self._entry("e2", "c2.pdb", 1)]
            ctrl, _panel, _errors, _model = self._make_controller(store_a, entries, active_targets=("e2",))
            ctrl.drafts[frozenset({"e1"})] = {"notes": "keep me"}

            # Store changes unexpectedly without discard_drafts()
            self.plugin.STATE.row_annotation_store = store_b
            ctrl.refresh()
            self.assertEqual(ctrl.drafts, {frozenset({"e1"}): {"notes": "keep me"}})
            self.assertTrue(ctrl.has_unsaved_drafts())

            # Explicit discard clears drafts and syncs draft_store
            ctrl.discard_drafts()
            self.assertFalse(ctrl.has_unsaved_drafts())
            self.assertIs(ctrl.draft_store, store_b)

    # ------------------------------------------------------------------
    # Requirement 2: Table model draft markers & status bar count
    # ------------------------------------------------------------------

    def test_table_model_renders_draft_markers_color_and_tooltip(self):
        entries = [self._entry("e1", "c1.pdb", 0), self._entry("e2", "c2.pdb", 1), self._entry("e3", "c3.pdb", 2)]
        self.plugin.STATE = self.plugin.AnnotatorState(source_mode="csv", entries=entries, all_entries=entries)
        model = self.plugin._DatasetTableModel()
        model.set_active(
            entries, (), "csv", "quality", {"e2": "Good", "e3": "Bad"}, draft_entry_ids={"e1", "e2"}
        )

        qt = sys.modules["pymol.Qt"].QtCore.Qt
        # e1: unsaved draft with no saved value
        idx1 = model.index(0, 3)
        self.assertEqual(model.data(idx1, qt.DisplayRole), "Draft")
        self.assertEqual(model.data(idx1, qt.ForegroundRole), _DummyColor(self.light_theme.status_caution_fg))
        self.assertEqual(model.data(idx1, qt.ToolTipRole), "Unsaved draft edits")

        # e2: unsaved draft on top of existing saved annotation
        idx2 = model.index(1, 3)
        self.assertEqual(model.data(idx2, qt.DisplayRole), "Good (draft)")
        self.assertEqual(model.data(idx2, qt.ForegroundRole), _DummyColor(self.light_theme.status_caution_fg))
        self.assertEqual(model.data(idx2, qt.ToolTipRole), "Good — Unsaved draft edits")

        # e3: saved annotation with no draft
        idx3 = model.index(2, 3)
        self.assertEqual(model.data(idx3, qt.DisplayRole), "Bad")
        self.assertEqual(model.data(idx3, qt.ForegroundRole), _DummyColor(self.light_theme.status_info_fg))
        self.assertEqual(model.data(idx3, qt.ToolTipRole), "Bad")

        # Clearing drafts emits dataChanged for affected rows and restores display
        model.dataChanged.emissions.clear()
        model.set_draft_entry_ids(frozenset())
        self.assertEqual(len(model.dataChanged.emissions), 2)
        self.assertEqual(model.data(idx1, qt.DisplayRole), "")
        self.assertEqual(model.data(idx2, qt.DisplayRole), "Good")

    def test_position_label_appends_unsaved_count_only_when_positive(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = AnnotationStore(Path(tmp) / "ann.jsonl")
            entries = [self._entry("e1", "c1.pdb", 0), self._entry("e2", "c2.pdb", 1)]
            ctrl, panel, _errors, _model = self._make_controller(store, entries)

            panel._last_position_counts = (1, 0)
            panel._refresh_unsaved_indicator()
            self.assertEqual(panel.position_label.text(), "1 reviewed")

            ctrl.drafts[frozenset({"e1"})] = {"notes": "draft"}
            ctrl._sync_draft_indicators()
            self.assertEqual(panel.position_label.text(), "1 reviewed · 1 unsaved")

            panel._last_position_counts = (1, 2)
            ctrl.drafts[frozenset({"e2"})] = {"notes": "draft 2"}
            ctrl._sync_draft_indicators()
            self.assertEqual(panel.position_label.text(), "1 reviewed · 2 later · 2 unsaved")

            ctrl.discard_drafts()
            self.assertEqual(panel.position_label.text(), "1 reviewed · 2 later")

    # ------------------------------------------------------------------
    # Requirement 3 & 4: _confirm_unsaved_drafts and guarded workflows
    # ------------------------------------------------------------------

    def test_confirm_unsaved_drafts_dialog_actions_for_destructive_and_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = AnnotationStore(Path(tmp) / "ann.jsonl")
            entries = [self._entry("e1", "c1.pdb", 0), self._entry("e2", "c2.pdb", 1)]
            ctrl, panel, _errors, _model = self._make_controller(store, entries)
            confirm = lambda action: self.plugin.StructureAnnotatorPanel._confirm_unsaved_drafts(panel, action)

            # Clean session: returns True without opening dialog
            self.assertTrue(confirm("close"))
            self.assertEqual(len(_FakeMessageBox.instances), 0)

            # Stage draft on e1
            ctrl.drafts[frozenset({"e1"})] = {"quality": "Good"}

            # Cancel keeps drafts intact
            _FakeMessageBox.next_choice_text = "Cancel"
            self.assertFalse(confirm("close"))
            box = _FakeMessageBox.instances[-1]
            self.assertIn("1 candidate has unsaved", box.text)
            self.assertEqual([t for _, t, _ in box.buttons], ["Save all drafts", "Discard drafts", "Cancel"])
            self.assertEqual(box.default_button.text, "Cancel")
            self.assertTrue(ctrl.has_unsaved_drafts())

            # Export -> "Export saved only" returns True AND preserves drafts
            _FakeMessageBox.next_choice_text = "Export saved only"
            self.assertTrue(confirm("export"))
            box = _FakeMessageBox.instances[-1]
            self.assertEqual([t for _, t, _ in box.buttons], ["Save all drafts", "Export saved only", "Cancel"])
            self.assertTrue(ctrl.has_unsaved_drafts())
            self.assertEqual(store.annotations_for("e1"), {})

            # Export -> "Save all drafts" commits draft before returning True
            _FakeMessageBox.next_choice_text = "Save all drafts"
            self.assertTrue(confirm("export"))
            self.assertFalse(ctrl.has_unsaved_drafts())
            self.assertEqual(store.annotations_for("e1"), {"quality": "Good"})

            # Destructive -> "Discard drafts" clears drafts and returns True
            ctrl.drafts[frozenset({"e2"})] = {"notes": "discard me"}
            _FakeMessageBox.next_choice_text = "Discard drafts"
            self.assertTrue(confirm("reload"))
            self.assertFalse(ctrl.has_unsaved_drafts())
            self.assertEqual(store.annotations_for("e2"), {})

    def test_lifecycle_and_export_entry_points_invoke_confirm_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = AnnotationStore(Path(tmp) / "ann.jsonl")
            entries = [self._entry("e1", "c1.pdb", 0)]
            ctrl, panel, _errors, _model = self._make_controller(store, entries)
            ctrl.drafts[frozenset({"e1"})] = {"quality": "Good"}
            self.plugin.STATE.dataset = types.SimpleNamespace(columns=())
            self.plugin.STATE.csv_path = "ssh://host/data/table.csv"

            calls = []
            panel._confirm_unsaved_drafts = lambda action: (calls.append(action), False)[1]
            panel._closed = False
            panel._batch_page = None
            panel._batch_is_busy = lambda: False
            panel._normalize_source_entry = lambda: True
            panel._update_source_mode = lambda: None
            panel._source_mode = lambda: "directory"

            # closeEvent
            event = _FakeEvent()
            self.plugin.StructureAnnotatorPanel.closeEvent(panel, event)
            self.assertTrue(event.ignored)

            # _reload_remote_data
            self.plugin.StructureAnnotatorPanel._reload_remote_data(panel)

            # _continue_last_review
            with mock.patch.object(self.plugin, "latest_config_snapshot", return_value={"config": {}}):
                self.plugin.StructureAnnotatorPanel._continue_last_review(panel)

            # _restore_history_snapshot
            self.plugin.StructureAnnotatorPanel._restore_history_snapshot(panel, {"config": {}})

            # _load_dataset (directory)
            self.plugin.StructureAnnotatorPanel._load_dataset(panel)

            # _load_csv_dataset
            self.plugin.StructureAnnotatorPanel._load_csv_dataset(panel)

            # _load_scene_groups
            self.plugin.StructureAnnotatorPanel._load_scene_groups(panel)

            # _open_batch_review
            self.plugin.StructureAnnotatorPanel._open_batch_review(panel, "/tmp/batch.csv")

            # _export_csv
            self.plugin.StructureAnnotatorPanel._export_csv(panel)

            # _export_review_handoff
            self.plugin.StructureAnnotatorPanel._export_review_handoff(panel)

            self.assertEqual(
                calls,
                ["close", "reload", "continue", "restore", "load", "load", "load", "load", "export", "export"],
            )
            # All drafts remained untouched because every guard returned False
            self.assertTrue(ctrl.has_unsaved_drafts())

    def test_export_review_handoff_respects_export_saved_only_and_save_all_drafts(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = AnnotationStore(Path(tmp) / "ann.jsonl")
            entries = [self._entry("e1", "c1.pdb", 0)]
            ctrl, panel, _errors, _model = self._make_controller(store, entries)
            self.plugin.STATE.dataset = types.SimpleNamespace(columns=())
            self.plugin.STATE.dataset_dir = tmp
            self.plugin.STATE.csv_path = os.path.join(tmp, "scores.csv")
            ctrl.drafts[frozenset({"e1"})] = {"quality": "Good"}
            panel._confirm_unsaved_drafts = lambda action: self.plugin.StructureAnnotatorPanel._confirm_unsaved_drafts(
                panel, action
            )

            out_saved_only = os.path.join(tmp, "handoff_saved_only.json")
            out_after_save = os.path.join(tmp, "handoff_after_save.json")

            # 1. Export saved only: omits unsaved draft, keeps draft in memory
            _FakeMessageBox.next_choice_text = "Export saved only"
            with mock.patch.object(
                sys.modules["pymol.Qt"].QtWidgets.QFileDialog,
                "getSaveFileName",
                return_value=(out_saved_only, "JSON Files (*.json)"),
            ):
                self.plugin.StructureAnnotatorPanel._export_review_handoff(panel)
            payload_1 = json.loads(Path(out_saved_only).read_text(encoding="utf-8"))
            self.assertEqual(payload_1["entries"][0]["annotations"], {})
            self.assertTrue(ctrl.has_unsaved_drafts())

            # 2. Save all drafts: commits draft first, then exports persisted value
            _FakeMessageBox.next_choice_text = "Save all drafts"
            with mock.patch.object(
                sys.modules["pymol.Qt"].QtWidgets.QFileDialog,
                "getSaveFileName",
                return_value=(out_after_save, "JSON Files (*.json)"),
            ):
                self.plugin.StructureAnnotatorPanel._export_review_handoff(panel)
            payload_2 = json.loads(Path(out_after_save).read_text(encoding="utf-8"))
            self.assertEqual(payload_2["entries"][0]["annotations"], {"quality": "Good"})
            self.assertFalse(ctrl.has_unsaved_drafts())

    def test_export_csv_respects_export_saved_only_and_save_all_drafts(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = AnnotationStore(Path(tmp) / "ann.jsonl")
            entries = [self._entry("e1", "c1.pdb", 0)]
            ctrl, panel, _errors, _model = self._make_controller(store, entries)
            self.plugin.STATE.dataset = types.SimpleNamespace(columns=())
            self.plugin.STATE.dataset_dir = tmp
            self.plugin.STATE.csv_path = os.path.join(tmp, "scores.csv")
            ctrl.drafts[frozenset({"e1"})] = {"quality": "Good"}
            panel._confirm_unsaved_drafts = lambda action: self.plugin.StructureAnnotatorPanel._confirm_unsaved_drafts(
                panel, action
            )

            out_saved_only = os.path.join(tmp, "export_saved_only.csv")
            out_after_save = os.path.join(tmp, "export_after_save.csv")
            observed = []

            def fake_sa_export_csv(path, raise_errors=False):
                observed.append((path, dict(store.annotations_for("e1", refresh=False))))
                return path

            # 1. Export saved only: store has no saved annotation yet, drafts remain intact
            _FakeMessageBox.next_choice_text = "Export saved only"
            with mock.patch.object(self.plugin, "sa_export_csv", side_effect=fake_sa_export_csv), \
                    mock.patch.object(
                        sys.modules["pymol.Qt"].QtWidgets.QFileDialog,
                        "getSaveFileName",
                        return_value=(out_saved_only, "CSV Files (*.csv)"),
                    ):
                self.plugin.StructureAnnotatorPanel._export_csv(panel)
            self.assertEqual(observed[-1], (out_saved_only, {}))
            self.assertTrue(ctrl.has_unsaved_drafts())

            # 2. Save all drafts: commits draft to store before calling sa_export_csv
            _FakeMessageBox.next_choice_text = "Save all drafts"
            with mock.patch.object(self.plugin, "sa_export_csv", side_effect=fake_sa_export_csv), \
                    mock.patch.object(
                        sys.modules["pymol.Qt"].QtWidgets.QFileDialog,
                        "getSaveFileName",
                        return_value=(out_after_save, "CSV Files (*.csv)"),
                    ):
                self.plugin.StructureAnnotatorPanel._export_csv(panel)
            self.assertEqual(observed[-1], (out_after_save, {"quality": "Good"}))
            self.assertFalse(ctrl.has_unsaved_drafts())


if __name__ == "__main__":
    unittest.main()
