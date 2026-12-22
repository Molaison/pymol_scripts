"""Unit tests for pausing CSV load when path_column is empty and using an editable column dropdown."""

import importlib
import sys
import types
import unittest
from unittest import mock


class _Signal:
    def __init__(self):
        self._callbacks = []

    def connect(self, callback):
        self._callbacks.append(callback)

    def emit(self, *args, **kwargs):
        for callback in list(self._callbacks):
            callback(*args, **kwargs)


class _FakeWidget:
    def __init__(self, parent=None):
        self._parent = parent
        self._hidden = False
        self._enabled = True
        self._focused = False
        self._layout = None
        self._properties = {}
        self._accessible_name = ""
        self._tooltip = ""
        self._children = []
        if parent is not None and hasattr(parent, "_children"):
            parent._children.append(self)

    def setParent(self, parent):
        if self._parent is not None and hasattr(self._parent, "_children") and self in self._parent._children:
            self._parent._children.remove(self)
        self._parent = parent
        if parent is not None and hasattr(parent, "_children") and self not in parent._children:
            parent._children.append(self)

    def parent(self):
        return self._parent

    def hide(self):
        self._hidden = True

    def show(self):
        self._hidden = False

    def setVisible(self, visible):
        self._hidden = not bool(visible)

    def isHidden(self):
        return self._hidden

    def isVisible(self):
        if self._hidden:
            return False
        if self._parent is not None and hasattr(self._parent, "isVisible"):
            return self._parent.isVisible()
        return True

    def setEnabled(self, enabled):
        self._enabled = bool(enabled)

    def isEnabled(self):
        return self._enabled

    def setFocus(self):
        self._focused = True

    def hasFocus(self):
        return self._focused

    def setProperty(self, name, value):
        self._properties[name] = value

    def property(self, name):
        return self._properties.get(name)

    def setAccessibleName(self, name):
        self._accessible_name = name

    def accessibleName(self):
        return self._accessible_name

    def setToolTip(self, tip):
        self._tooltip = tip

    def toolTip(self):
        return self._tooltip

    def layout(self):
        return self._layout

    def setLayout(self, layout):
        self._layout = layout


class _FakeLineEdit(_FakeWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._text = ""
        self._placeholder = ""
        self._readonly = False
        self.textChanged = _Signal()
        self.textEdited = _Signal()
        self.editingFinished = _Signal()
        self.returnPressed = _Signal()

    def text(self):
        return self._text

    def setText(self, text):
        self._text = str(text)

    def clear(self):
        self._text = ""

    def setPlaceholderText(self, text):
        self._placeholder = text

    def placeholderText(self):
        return self._placeholder

    def setReadOnly(self, readonly):
        self._readonly = bool(readonly)


class _FakeLabel(_FakeWidget):
    def __init__(self, text_or_parent="", parent=None):
        if isinstance(text_or_parent, _FakeWidget):
            super().__init__(text_or_parent)
            self._text = ""
        else:
            super().__init__(parent)
            self._text = str(text_or_parent)
        self._word_wrap = False

    def text(self):
        return self._text

    def setText(self, text):
        self._text = str(text)

    def clear(self):
        self._text = ""

    def setWordWrap(self, wrap):
        self._word_wrap = bool(wrap)


class _FakeComboBox(_FakeWidget):
    NoInsert = 0

    def __init__(self, parent=None):
        super().__init__(parent)
        self._editable = False
        self._line_edit = None
        self._items = []
        self._data = []
        self._current_index = -1
        self._insert_policy = None
        self._signals_blocked = False
        self.popup_calls = 0
        self.currentIndexChanged = _Signal()
        self.currentTextChanged = _Signal()

    def setEditable(self, editable):
        self._editable = bool(editable)
        if self._editable and self._line_edit is None:
            self._line_edit = _FakeLineEdit(self)

    def isEditable(self):
        return self._editable

    def lineEdit(self):
        return self._line_edit

    def setInsertPolicy(self, policy):
        self._insert_policy = policy

    def insertPolicy(self):
        return self._insert_policy

    def blockSignals(self, blocked):
        previous = self._signals_blocked
        self._signals_blocked = bool(blocked)
        return previous

    def clear(self):
        self._items.clear()
        self._data.clear()
        self._current_index = -1
        if self._line_edit is not None:
            self._line_edit.clear()

    def addItem(self, text, data=None):
        self._items.append(str(text))
        self._data.append(data)
        if self._current_index == -1:
            self._current_index = 0
            if self._line_edit is not None:
                self._line_edit.setText(self._items[0])

    def addItems(self, items):
        for item in items:
            self.addItem(item)

    def items(self):
        return list(self._items)

    def findText(self, text):
        try:
            return self._items.index(str(text))
        except ValueError:
            return -1

    def findData(self, data):
        try:
            return self._data.index(data)
        except ValueError:
            return -1

    def currentIndex(self):
        return self._current_index

    def setCurrentIndex(self, index):
        self._current_index = int(index)
        if self._line_edit is not None:
            if 0 <= self._current_index < len(self._items):
                self._line_edit.setText(self._items[self._current_index])
            else:
                self._line_edit.clear()

    def currentText(self):
        if self._line_edit is not None:
            return self._line_edit.text()
        if 0 <= self._current_index < len(self._items):
            return self._items[self._current_index]
        return ""

    def setCurrentText(self, text):
        text = str(text)
        idx = self.findText(text)
        if idx >= 0:
            self._current_index = idx
        if self._line_edit is not None:
            self._line_edit.setText(text)

    def currentData(self):
        if 0 <= self._current_index < len(self._data):
            return self._data[self._current_index]
        return None

    def showPopup(self):
        self.popup_calls += 1


class _FakeButton(_FakeWidget):
    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._text = str(text)
        self.clicked = _Signal()

    def setAutoDefault(self, value):
        pass

    def setText(self, text):
        self._text = str(text)

    def text(self):
        return self._text


class _FakeFormLayout:
    def __init__(self, parent=None):
        self._parent = parent
        self.rows = []
        if parent is not None:
            parent.setLayout(self)

    def setContentsMargins(self, *args):
        pass

    def addRow(self, *args):
        self.rows.append(args)
        for item in args:
            if isinstance(item, _FakeWidget) and self._parent is not None:
                item.setParent(self._parent)


class _FakeHBoxLayout(_FakeFormLayout):
    def addWidget(self, widget, *args):
        self.rows.append((widget,))
        if isinstance(widget, _FakeWidget) and self._parent is not None:
            widget.setParent(self._parent)


class _FakeGroupBox(_FakeWidget):
    def __init__(self, title="", parent=None):
        super().__init__(parent)
        self._title = title


class _FakeCollapsibleSection(_FakeWidget):
    def __init__(self, title="", parent=None):
        super().__init__(parent)
        self.title = title
        self.content = _FakeWidget(self)
        self.toggle = _FakeButton(title, self)


class _FakeColumnPicker(_FakeWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.selectionChanged = _Signal()
        self.columns = ()
        self.selected = ()

    def set_columns(self, columns, selected=()):
        self.columns = tuple(columns)
        self.selected = tuple(selected)


def _install_fake_env():
    """Return a dict of stubbed modules when PyMOL/Qt/numpy are unavailable."""
    qt_widgets = types.SimpleNamespace(
        QApplication=types.SimpleNamespace(instance=lambda: None, activeWindow=lambda: None),
        QWidget=_FakeWidget,
        QLineEdit=_FakeLineEdit,
        QLabel=_FakeLabel,
        QComboBox=_FakeComboBox,
        QPushButton=_FakeButton,
        QFormLayout=_FakeFormLayout,
        QHBoxLayout=_FakeHBoxLayout,
        QVBoxLayout=_FakeHBoxLayout,
        QGridLayout=_FakeHBoxLayout,
        QGroupBox=_FakeGroupBox,
        QDialog=_FakeWidget,
        QCheckBox=_FakeWidget,
        QPlainTextEdit=_FakeWidget,
        QSpinBox=_FakeWidget,
        QFileDialog=_FakeWidget,
        QFrame=types.SimpleNamespace(NoFrame=0),
        QScrollArea=_FakeWidget,
    )
    qt_core = types.SimpleNamespace(
        QObject=object,
        QTimer=_FakeWidget,
        QAbstractTableModel=object,
        Signal=lambda *a, **kw: _Signal(),
        Qt=types.SimpleNamespace(),
    )
    qt_gui = types.SimpleNamespace()
    pymol_qt = types.ModuleType("pymol.Qt")
    pymol_qt.QtCore = qt_core
    pymol_qt.QtWidgets = qt_widgets
    pymol_qt.QtGui = qt_gui
    pymol_cmd = types.SimpleNamespace(extend=lambda *a, **kw: None, keyword={})
    pymol_mod = types.ModuleType("pymol")
    pymol_mod.cmd = pymol_cmd
    pymol_mod.Qt = pymol_qt
    pymol_mod.gui = types.SimpleNamespace(get_qtwindow=lambda: None)
    stubs = {
        "pymol": pymol_mod,
        "pymol.Qt": pymol_qt,
        "pymol.cmd": pymol_cmd,
    }
    if "numpy" not in sys.modules:
        try:
            importlib.import_module("numpy")
        except ImportError:
            stubs["numpy"] = types.ModuleType("numpy")
    return stubs, qt_widgets


class CsvColumnDropdownTests(unittest.TestCase):
    def setUp(self):
        self._saved_modules = {name: sys.modules.get(name) for name in (
            "pymol", "pymol.Qt", "pymol.cmd", "numpy",
            "pymolplugins.annotation.panel_layout",
            "pymolplugins.annotation.plugin",
            "pymolplugins.annotation.panel_style",
            "pymolplugins.annotation.qt_widgets",
            "pymolplugins.annotation.mapping_widgets",
            "pymolplugins.annotation.review_widgets",
            "pymolplugins.ui",
            "pymolplugins.ui.panel_style",
            "pymolplugins.ui.icons",
            "pymolplugins.ui.interactions",
            "pymolplugins.ui.ux_widgets",
        )}
        stubs, self.qt_widgets = _install_fake_env()
        for name, mod in stubs.items():
            sys.modules[name] = mod

        # Stub lightweight UI dependencies imported at module top-level by panel_layout
        ui_pkg = types.ModuleType("pymolplugins.ui")
        ui_pkg.__path__ = []
        sys.modules["pymolplugins.ui"] = ui_pkg

        qt_widgets_mod = types.ModuleType("pymolplugins.annotation.qt_widgets")
        qt_widgets_mod.CollapsibleSection = _FakeCollapsibleSection
        qt_widgets_mod.ColumnPicker = _FakeColumnPicker
        qt_widgets_mod.qt_enum = lambda *a: 0
        sys.modules["pymolplugins.annotation.qt_widgets"] = qt_widgets_mod

        mapping_widgets_mod = types.ModuleType("pymolplugins.annotation.mapping_widgets")
        mapping_widgets_mod.format_combo = lambda: _FakeComboBox()
        sys.modules["pymolplugins.annotation.mapping_widgets"] = mapping_widgets_mod

        review_widgets_mod = types.ModuleType("pymolplugins.annotation.review_widgets")
        review_widgets_mod.ScoreFooter = _FakeWidget
        sys.modules["pymolplugins.annotation.review_widgets"] = review_widgets_mod

        panel_style_mod = types.ModuleType("pymolplugins.ui.panel_style")
        panel_style_mod.ErrorBanner = _FakeWidget
        panel_style_mod.ElidedLabel = _FakeLabel
        panel_style_mod.InlineFeedbackBar = _FakeWidget
        panel_style_mod.StatusLabel = _FakeLabel
        panel_style_mod.apply_style = lambda *a, **kw: None
        panel_style_mod.card = lambda *a, **kw: _FakeWidget()
        sys.modules["pymolplugins.ui.panel_style"] = panel_style_mod
        sys.modules["pymolplugins.annotation.panel_style"] = panel_style_mod

        icons_mod = types.ModuleType("pymolplugins.ui.icons")
        icons_mod.set_tool_icon = lambda *a, **kw: None
        sys.modules["pymolplugins.ui.icons"] = icons_mod

        interactions_mod = types.ModuleType("pymolplugins.ui.interactions")
        interactions_mod.install_wheel_guard = lambda *a, **kw: None
        sys.modules["pymolplugins.ui.interactions"] = interactions_mod

        ux_widgets_mod = types.ModuleType("pymolplugins.ui.ux_widgets")
        ux_widgets_mod.ActiveModeChipBar = _FakeWidget
        ux_widgets_mod.InlineJumpBadge = _FakeWidget
        sys.modules["pymolplugins.ui.ux_widgets"] = ux_widgets_mod

        sys.modules.pop("pymolplugins.annotation.panel_layout", None)
        sys.modules.pop("pymolplugins.annotation.plugin", None)
        self.panel_layout = importlib.import_module("pymolplugins.annotation.panel_layout")
        self.plugin = importlib.import_module("pymolplugins.annotation.plugin")

    def tearDown(self):
        for name, mod in self._saved_modules.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod

    def _build_panel_stub(self):
        panel = self.plugin.StructureAnnotatorPanel.__new__(self.plugin.StructureAnnotatorPanel)
        panel._column_headers = ()
        panel._column_bindings = {
            "path": mock.Mock(),
            "id": mock.Mock(),
            "label": mock.Mock(),
        }
        panel._source_review_config = {}
        panel._source_columns_explicit = False
        panel._pending_csv_action = ""
        panel._header_csv_path = ""
        panel._header_options = ("", "")
        panel._csv_task_id = ""
        panel._csv_task_kind = ""
        panel._source_widgets_csv_path = ""
        panel._history_restore = None
        panel._preview_arguments_fingerprint = None
        panel._prepared_preview = None
        panel.source_location = types.SimpleNamespace(source=lambda p: p)
        panel.csv_edit = _FakeLineEdit()
        panel.csv_edit.setText("/tmp/custom.csv")
        panel.path_column_combo = _FakeComboBox()
        panel.path_column_combo.setEditable(True)
        panel.path_column_combo.setInsertPolicy(_FakeComboBox.NoInsert)
        panel.path_column_edit = panel.path_column_combo.lineEdit()
        panel.id_column_edit = _FakeLineEdit()
        panel.label_column_edit = _FakeLineEdit()
        panel.display_columns_edit = _FakeLineEdit()
        panel.display_columns_edit.setText("[]")
        panel.encoding_combo = _FakeComboBox()
        panel.encoding_combo.setEditable(True)
        panel.delimiter_combo = _FakeComboBox()
        panel.delimiter_combo.setEditable(True)
        panel.mapping_profile_combo = _FakeComboBox()
        panel.mapping_profile_combo.setEditable(True)
        panel.source_base_edit = _FakeLineEdit()
        panel.stage_root_edit = _FakeLineEdit()
        panel.stage_alias_edit = _FakeLineEdit()
        panel.source_column_picker = _FakeColumnPicker()
        panel.column_picker = _FakeColumnPicker()
        panel.csv_columns_section = _FakeWidget()
        panel.csv_columns_section.hide()
        panel.path_column_combo.setParent(panel.csv_columns_section)
        panel.header_status_label = _FakeLabel(panel.csv_columns_section)
        panel.header_status_label.setProperty("role", "muted")
        panel.error_label = _FakeLabel()
        panel.error_label.setText("Previous error")
        panel.error_label.show()
        panel.status_label = _FakeLabel()
        panel.main_tabs = types.SimpleNamespace(currentIndex=lambda: 1)
        return panel

    def test_csv_fields_uses_editable_combo_and_visible_muted_status_inside_hidden_section(self):
        panel = _FakeWidget()
        panel.source_options_section = _FakeCollapsibleSection("Import options")
        _FakeFormLayout(panel.source_options_section.content)
        for callback in (
            "_source_columns_selected",
            "_mapping_profile_changed",
            "_edit_mapping_profiles",
            "_mapping_format_changed",
            "_mapping_access_changed",
            "_preview_csv",
            "_check_review_bundle",
        ):
            setattr(panel, callback, lambda *a, **kw: None)

        form = _FakeFormLayout(_FakeWidget())
        self.panel_layout._csv_fields(panel, form)

        self.assertIsInstance(panel.path_column_combo, _FakeComboBox)
        self.assertTrue(panel.path_column_combo.isEditable())
        self.assertEqual(panel.path_column_combo.insertPolicy(), _FakeComboBox.NoInsert)
        self.assertIs(panel.path_column_edit, panel.path_column_combo.lineEdit())
        self.assertEqual(panel.path_column_edit.placeholderText(), "Choose a column")
        self.assertEqual(panel.path_column_edit.accessibleName(), "Structure column")
        self.assertIn("structure file paths", panel.path_column_edit.toolTip())

        # Blank-state startup keeps csv_columns_section (and its children) hidden
        self.assertTrue(panel.csv_columns_section.isHidden())
        self.assertFalse(panel.path_column_combo.isVisible())
        self.assertFalse(panel.path_column_edit.isVisible())
        self.assertFalse(panel.header_status_label.isVisible())

        # header_status_label has role="muted" and becomes visible with csv_columns_section
        self.assertEqual(panel.header_status_label.property("role"), "muted")
        self.assertIs(panel.header_status_label.parent(), panel.csv_columns_section)
        self.assertIs(panel.path_column_combo.parent(), panel.csv_columns_section)
        panel.csv_columns_section.setVisible(True)
        self.assertTrue(panel.path_column_combo.isVisible())
        self.assertTrue(panel.header_status_label.isVisible())

    def test_set_column_catalog_populates_combo_and_preserves_text(self):
        panel = self._build_panel_stub()
        columns = ("design_id", "model_pdb", "iptm", "pae")

        # Empty text stays empty (does not auto-select first item)
        panel.path_column_edit.clear()
        panel._set_column_catalog(columns)
        self.assertEqual(panel.path_column_combo.items(), list(columns))
        self.assertEqual(panel.path_column_edit.text(), "")
        self.assertEqual(panel.path_column_combo.currentIndex(), -1)
        panel._column_bindings["path"].set_columns.assert_called_with(columns)
        self.assertTrue(panel.csv_columns_section.isVisible())
        self.assertTrue(panel.header_status_label.isVisible())

        # Non-empty text is preserved and matched in the combo
        panel.path_column_edit.setText("model_pdb")
        panel._set_column_catalog(columns)
        self.assertEqual(panel.path_column_edit.text(), "model_pdb")
        self.assertEqual(panel.path_column_combo.currentIndex(), 1)

    def test_accept_csv_header_pauses_load_and_opens_dropdown_for_nonstandard_headers(self):
        panel = self._build_panel_stub()
        panel._pending_csv_action = "load"
        panel._load_csv_dataset = mock.Mock()
        panel._preview_csv = mock.Mock()

        panel._accept_csv_header({
            "columns": ("design_id", "model_pdb", "iptm", "pae"),
            "encoding": "utf-8",
            "input_delimiter": "comma",
            "saved_state": {},
            "review_config": {},
        })

        panel._load_csv_dataset.assert_not_called()
        panel._preview_csv.assert_not_called()
        self.assertTrue(panel.error_label.isHidden())
        self.assertEqual(panel.error_label.text(), "")
        self.assertTrue(panel.csv_columns_section.isVisible())
        self.assertTrue(panel.header_status_label.isVisible())
        self.assertIn("4 columns found", panel.header_status_label.text())
        self.assertIn("Open", panel.header_status_label.text())
        self.assertEqual(panel.path_column_combo.items(), ["design_id", "model_pdb", "iptm", "pae"])
        self.assertEqual(panel.path_column_edit.text(), "")
        self.assertTrue(panel.path_column_edit.hasFocus())
        self.assertEqual(panel.path_column_combo.popup_calls, 1)

    def test_accept_csv_header_auto_loads_standard_or_saved_review_path_column(self):
        # Standard header match
        panel = self._build_panel_stub()
        panel._pending_csv_action = "load"
        panel._load_csv_dataset = mock.Mock()
        panel._accept_csv_header({
            "columns": ("design_id", "structure_path", "iptm"),
            "encoding": "utf-8",
            "input_delimiter": "comma",
            "saved_state": {},
            "review_config": {},
        })
        self.assertEqual(panel.path_column_edit.text(), "structure_path")
        self.assertEqual(panel.path_column_combo.popup_calls, 0)
        panel._load_csv_dataset.assert_called_once()

        # Saved review.json path_column match
        panel2 = self._build_panel_stub()
        panel2._pending_csv_action = "load"
        panel2._load_csv_dataset = mock.Mock()
        panel2._accept_csv_header({
            "columns": ("design_id", "model_pdb", "iptm"),
            "encoding": "utf-8",
            "input_delimiter": "comma",
            "saved_state": {},
            "review_config": {"path_column": "model_pdb"},
        })
        self.assertEqual(panel2.path_column_edit.text(), "model_pdb")
        self.assertEqual(panel2.path_column_combo.popup_calls, 0)
        panel2._load_csv_dataset.assert_called_once()

    def test_load_and_preview_guard_empty_path_column_after_headers_load(self):
        panel = self._build_panel_stub()
        panel._column_headers = ("design_id", "model_pdb", "iptm", "pae")
        panel._csv_access_ready = mock.Mock(return_value=True)
        panel._ensure_csv_headers = mock.Mock(return_value=True)
        panel._start_csv_task = mock.Mock()
        panel._sync_to_state = mock.Mock()

        panel.path_column_edit.setText("   ")
        panel._load_csv_dataset()
        panel._start_csv_task.assert_not_called()
        panel._sync_to_state.assert_not_called()
        self.assertTrue(panel.error_label.isHidden())
        self.assertTrue(panel.path_column_edit.hasFocus())
        self.assertEqual(panel.path_column_combo.popup_calls, 1)
        self.assertIn("Open", panel.header_status_label.text())

        panel.path_column_edit.clear()
        panel._preview_csv()
        panel._start_csv_task.assert_not_called()
        self.assertEqual(panel.path_column_combo.popup_calls, 2)
        self.assertIn("Preview paths", panel.header_status_label.text())


if __name__ == "__main__":
    unittest.main()
