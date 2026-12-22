"""Unit tests for RemotePathDialog folder selection, in-dialog cancel, and error styling."""

import importlib
import sys
import threading
import time
import types
import unittest
from unittest.mock import patch

from pymolplugins.remote.ssh import SshCancelled, SshClient, SshError, SshLocation


def _build_fake_qt():
    class Signal:
        def __init__(self):
            self._slots = []

        def connect(self, slot):
            self._slots.append(slot)

        def emit(self, *args):
            for slot in list(self._slots):
                slot(*args)

    class FakeStyle:
        def __init__(self):
            self.unpolished = []
            self.polished = []

        def unpolish(self, widget):
            self.unpolished.append((widget, widget.property("role")))

        def polish(self, widget):
            self.polished.append((widget, widget.property("role")))

    class FakeWidget:
        def __init__(self, parent=None):
            self._parent = parent
            self._enabled = True
            self._props = {}
            self._style = FakeStyle()
            self._updates = 0
            self._filters = []

        def setEnabled(self, enabled):
            self._enabled = bool(enabled)

        def isEnabled(self):
            return self._enabled

        def setProperty(self, name, value):
            self._props[name] = value

        def property(self, name):
            return self._props.get(name)

        def style(self):
            return self._style

        def update(self):
            self._updates += 1

        def installEventFilter(self, flt):
            self._filters.append(flt)

        def setWordWrap(self, _wrap):
            pass

        def setWindowTitle(self, _title):
            pass

        def resize(self, _w, _h):
            pass

    class FakeDialog(FakeWidget):
        Accepted = 1
        Rejected = 0

        def __init__(self, parent=None):
            super().__init__(parent)
            self._result = None
            self.finished = Signal()

        def accept(self):
            self._result = self.Accepted
            self.finished.emit(self.Accepted)

        def reject(self):
            self._result = self.Rejected
            self.finished.emit(self.Rejected)

        def result(self):
            return self._result

        def eventFilter(self, _obj, _event):
            return False

    class FakeLayout:
        def __init__(self, _parent=None):
            pass

        def addWidget(self, *_args):
            pass

        def addLayout(self, *_args):
            pass

    class FakeLineEdit(FakeWidget):
        def __init__(self, text="", parent=None):
            super().__init__(parent)
            self._text = text
            self.returnPressed = Signal()
            self.textChanged = Signal()

        def text(self):
            return self._text

        def setText(self, text):
            if text != self._text:
                self._text = text
                self.textChanged.emit(text)

        def clear(self):
            self.setText("")

        def setPlaceholderText(self, _text):
            pass

    class FakePushButton(FakeWidget):
        def __init__(self, text="", parent=None):
            super().__init__(parent)
            self._text = text
            self.clicked = Signal()

        def text(self):
            return self._text

        def setText(self, text):
            self._text = text

    class FakeLabel(FakeWidget):
        def __init__(self, text="", parent=None):
            super().__init__(parent)
            self._text = text

        def text(self):
            return self._text

        def setText(self, text):
            self._text = text

    class FakeListWidgetItem:
        def __init__(self, text, parent=None):
            self._text = text
            self._data = {}
            if parent is not None:
                parent._add_item(self)

        def text(self):
            return self._text

        def setData(self, role, value):
            self._data[role] = value

        def data(self, role):
            return self._data.get(role)

    class FakeListWidget(FakeWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            self._items = []
            self._current_row = -1
            self._selected_rows = set()
            self.itemDoubleClicked = Signal()

        def _add_item(self, item):
            self._items.append(item)

        def clear(self):
            self._items.clear()
            self._current_row = -1
            self._selected_rows.clear()

        def count(self):
            return len(self._items)

        def item(self, row):
            return self._items[row]

        def currentRow(self):
            return self._current_row

        def setCurrentRow(self, row):
            if 0 <= row < len(self._items):
                self._current_row = row
                self._selected_rows = {row}
            else:
                self._current_row = -1
                self._selected_rows.clear()

        def currentItem(self):
            if 0 <= self._current_row < len(self._items):
                return self._items[self._current_row]
            return None

        def clearSelection(self):
            self._selected_rows.clear()

        def selectedItems(self):
            return [self._items[i] for i in sorted(self._selected_rows) if 0 <= i < len(self._items)]

    class FakeDialogButtonBox(FakeWidget):
        Open = 1
        Cancel = 2

        def __init__(self, flags=0, parent=None):
            super().__init__(parent)
            self._buttons = {}
            if flags & self.Open:
                self._buttons[self.Open] = FakePushButton("Open")
            if flags & self.Cancel:
                self._buttons[self.Cancel] = FakePushButton("Cancel")
            self.accepted = Signal()
            self.rejected = Signal()

        def button(self, role):
            return self._buttons[role]

    class FakeTimer:
        def __init__(self, _parent=None):
            self.timeout = Signal()
            self.active = False

        def setInterval(self, _ms):
            pass

        def start(self):
            self.active = True

        def stop(self):
            self.active = False

    class FakeEvent:
        KeyPress = 6

        def __init__(self, key):
            self._key = key

        def type(self):
            return self.KeyPress

        def key(self):
            return self._key

    qt_core = types.ModuleType("QtCore")
    qt_core.Qt = types.SimpleNamespace(
        UserRole=256,
        Key_Down=1,
        Key_Up=2,
        Key_Return=3,
        Key_Enter=4,
    )
    qt_core.QEvent = FakeEvent
    qt_core.QTimer = FakeTimer
    qt_core.Signal = Signal
    qt_core.QCoreApplication = types.SimpleNamespace(instance=lambda: None)
    qt_core.QThread = types.SimpleNamespace(currentThread=lambda: None)

    qt_widgets = types.ModuleType("QtWidgets")
    qt_widgets.QWidget = FakeWidget
    qt_widgets.QDialog = FakeDialog
    qt_widgets.QVBoxLayout = FakeLayout
    qt_widgets.QHBoxLayout = FakeLayout
    qt_widgets.QFormLayout = FakeLayout
    qt_widgets.QLineEdit = FakeLineEdit
    qt_widgets.QPushButton = FakePushButton
    qt_widgets.QLabel = FakeLabel
    qt_widgets.QListWidget = FakeListWidget
    qt_widgets.QListWidgetItem = FakeListWidgetItem
    qt_widgets.QDialogButtonBox = FakeDialogButtonBox
    qt_widgets.QComboBox = FakeWidget
    qt_widgets.QCheckBox = FakeWidget
    qt_widgets.QCompleter = FakeWidget
    qt_widgets.QFileDialog = FakeWidget
    qt_widgets.QMessageBox = FakeWidget
    qt_widgets.QTextBrowser = FakeWidget
    qt_widgets.QLayout = types.SimpleNamespace(SetFixedSize=0)

    qt_mod = types.ModuleType("pymol.Qt")
    qt_mod.QtCore = qt_core
    qt_mod.QtGui = types.ModuleType("QtGui")
    qt_mod.QtWidgets = qt_widgets

    pymol_mod = types.ModuleType("pymol")
    pymol_mod.Qt = qt_mod
    return pymol_mod, qt_mod, FakeEvent


def _drain(dialog, timeout=5.0):
    deadline = time.monotonic() + timeout
    while dialog.future is not None:
        dialog._poll()
        if dialog.future is None:
            return
        if time.monotonic() >= deadline:
            raise TimeoutError("Timed out waiting for RemotePathDialog._poll")
        time.sleep(0.01)


class RemotePathDialogTests(unittest.TestCase):
    def setUp(self):
        self._saved = {
            name: sys.modules.get(name)
            for name in (
                "pymol",
                "pymol.Qt",
                "pymolplugins.host.workspace",
                "pymolplugins.annotation.ssh_widgets",
                "pymolplugins.annotation.qt_widgets",
            )
        }
        pymol_mod, qt_mod, self.FakeEvent = _build_fake_qt()
        sys.modules["pymol"] = pymol_mod
        sys.modules["pymol.Qt"] = qt_mod
        workspace_stub = types.ModuleType("pymolplugins.host.workspace")
        workspace_stub.window_settings = lambda: None
        sys.modules["pymolplugins.host.workspace"] = workspace_stub
        qt_widgets_stub = types.ModuleType("pymolplugins.annotation.qt_widgets")
        qt_widgets_stub.CollapsibleSection = object
        qt_widgets_stub.ColumnCompletion = object
        sys.modules["pymolplugins.annotation.qt_widgets"] = qt_widgets_stub
        sys.modules.pop("pymolplugins.annotation.ssh_widgets", None)
        self.ssh_widgets = importlib.import_module("pymolplugins.annotation.ssh_widgets")
        self.RemotePathDialog = self.ssh_widgets.RemotePathDialog
        self.Qt = qt_mod.QtCore.Qt
        self.location = SshLocation("cluster", "/data/structures")

    def tearDown(self):
        for name, mod in self._saved.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod

    def _listing(self, path, entries):
        return {"path": path, "entries": entries}

    def test_directory_mode_selects_displayed_dir_not_subfolder(self):
        listings = {
            "/data/structures": self._listing(
                "/data/structures",
                [
                    {"name": "archive", "path": "/data/structures/archive", "directory": True, "file": False},
                    {"name": "model.pdb", "path": "/data/structures/model.pdb", "directory": False, "file": True},
                ],
            ),
            "/data/structures/archive": self._listing("/data/structures/archive", []),
        }

        def fake_list(_client, path, *, cancel_event=None):
            return listings[path]

        with patch.object(SshClient, "list_directory", fake_list):
            dialog = self.RemotePathDialog(self.location, directory=True)
            _drain(dialog)
            self.assertEqual(dialog.items.count(), 1)
            self.assertIsNone(dialog.items.currentItem())
            self.assertEqual(dialog.items.currentRow(), -1)
            self.assertEqual(dialog.items.selectedItems(), [])
            self.assertEqual(dialog.status.property("role"), "muted")

            # Even if a subfolder is highlighted, Choose folder returns displayed directory.
            dialog.items.setCurrentRow(0)
            dialog.buttons.accepted.emit()
            self.assertEqual(dialog.result(), dialog.Accepted)
            self.assertEqual(dialog.selected_path, "/data/structures")

    def test_directory_mode_double_click_and_search_enter_navigate_subfolders(self):
        listings = {
            "/data/structures": self._listing(
                "/data/structures",
                [
                    {"name": "archive", "path": "/data/structures/archive", "directory": True, "file": False},
                    {"name": "beta", "path": "/data/structures/beta", "directory": True, "file": False},
                ],
            ),
            "/data/structures/archive": self._listing("/data/structures/archive", []),
            "/data/structures/beta": self._listing("/data/structures/beta", []),
        }

        def fake_list(_client, path, *, cancel_event=None):
            return listings[path]

        with patch.object(SshClient, "list_directory", fake_list):
            dialog = self.RemotePathDialog(self.location, directory=True)
            _drain(dialog)
            self.assertIsNone(dialog.items.currentItem())

            # Filtering selects row 0 and Enter navigates into it.
            dialog.search.setText("arc")
            self.assertEqual(dialog.items.count(), 1)
            self.assertEqual(dialog.items.currentItem().text(), "archive/")
            dialog.eventFilter(dialog.search, self.FakeEvent(self.Qt.Key_Return))
            _drain(dialog)
            self.assertEqual(dialog.current_path, "/data/structures/archive")
            self.assertEqual(dialog.path.text(), "/data/structures/archive")
            self.assertEqual(dialog.search.text(), "")

            # Navigate back up and double-click beta/.
            dialog._up()
            _drain(dialog)
            self.assertEqual(dialog.current_path, "/data/structures")
            self.assertIsNone(dialog.items.currentItem())
            beta_item = dialog.items.item(1)
            dialog._activate(beta_item)
            _drain(dialog)
            self.assertEqual(dialog.current_path, "/data/structures/beta")

            dialog.buttons.accepted.emit()
            self.assertEqual(dialog.result(), dialog.Accepted)
            self.assertEqual(dialog.selected_path, "/data/structures/beta")

    def test_file_mode_preserves_row_zero_selection_and_choose_file(self):
        listings = {
            "/data/structures": self._listing(
                "/data/structures",
                [
                    {"name": "model.pdb", "path": "/data/structures/model.pdb", "directory": False, "file": True},
                    {"name": "archive", "path": "/data/structures/archive", "directory": True, "file": False},
                ],
            ),
        }

        with patch.object(SshClient, "list_directory", lambda _c, p, cancel_event=None: listings[p]):
            dialog = self.RemotePathDialog(self.location, directory=False)
            _drain(dialog)
            self.assertEqual(dialog.items.currentRow(), 0)
            self.assertEqual(dialog.items.currentItem().text(), "model.pdb")
            dialog.buttons.accepted.emit()
            self.assertEqual(dialog.result(), dialog.Accepted)
            self.assertEqual(dialog.selected_path, "/data/structures/model.pdb")

    def test_mid_load_cancel_aborts_read_keeps_dialog_open_and_second_cancel_rejects(self):
        started = threading.Event()
        observed_cancel_events = []

        def fake_list(_client, path, *, cancel_event=None):
            if path == "/data/structures":
                return self._listing(
                    "/data/structures",
                    [{"name": "slow", "path": "/data/structures/slow", "directory": True, "file": False}],
                )
            observed_cancel_events.append(cancel_event)
            started.set()
            if cancel_event is not None:
                cancel_event.wait(5)
            raise SshCancelled("Cancelled")

        with patch.object(SshClient, "list_directory", fake_list):
            dialog = self.RemotePathDialog(self.location, directory=True)
            _drain(dialog)
            self.assertEqual(dialog.current_path, "/data/structures")

            # Start slow load.
            dialog.path.setText("/data/structures/slow")
            dialog._load()
            self.assertTrue(started.wait(5))
            self.assertFalse(dialog.path.isEnabled())
            self.assertFalse(dialog.up.isEnabled())
            self.assertFalse(dialog.go.isEnabled())
            self.assertFalse(dialog.items.isEnabled())
            self.assertFalse(dialog.buttons.button(dialog.buttons.Open).isEnabled())

            # First Cancel aborts active read and keeps dialog open.
            first_cancel_event = dialog.cancel
            dialog.buttons.rejected.emit()
            self.assertIsNone(dialog.result())
            self.assertIsNone(dialog.future)
            self.assertTrue(first_cancel_event.is_set())
            self.assertEqual(dialog.path.text(), "/data/structures")
            self.assertTrue(dialog.path.isEnabled())
            self.assertTrue(dialog.up.isEnabled())
            self.assertTrue(dialog.go.isEnabled())
            self.assertTrue(dialog.items.isEnabled())
            self.assertTrue(dialog.buttons.button(dialog.buttons.Open).isEnabled())
            self.assertEqual(dialog.status.property("role"), "muted")

            # Starting a new load must not un-cancel the previous worker's event.
            dialog.path.setText("/data/structures")
            dialog._load()
            self.assertTrue(first_cancel_event.is_set())
            self.assertIsNot(dialog.cancel, first_cancel_event)
            _drain(dialog)

            # Second Cancel while idle rejects the dialog.
            dialog.buttons.rejected.emit()
            self.assertEqual(dialog.result(), dialog.Rejected)

    def test_error_sets_error_role_and_repolishes_status(self):
        def fake_list(_client, path, *, cancel_event=None):
            if path == "/data/structures":
                return self._listing("/data/structures", [])
            raise SshError("No such file or directory")

        with patch.object(SshClient, "list_directory", fake_list):
            dialog = self.RemotePathDialog(self.location, directory=True)
            _drain(dialog)
            self.assertEqual(dialog.status.property("role"), "muted")
            style = dialog.status.style()
            unpolish_before = len(style.unpolished)
            polish_before = len(style.polished)

            dialog.path.setText("/data/structures/missing")
            dialog._load()
            _drain(dialog)
            self.assertEqual(dialog.current_path, "/data/structures")
            self.assertEqual(dialog.path.text(), "/data/structures")
            self.assertEqual(dialog.status.property("role"), "error")
            self.assertIn("No such file or directory", dialog.status.text())
            self.assertEqual(len(style.unpolished), unpolish_before + 1)
            self.assertEqual(len(style.polished), polish_before + 1)
            self.assertEqual(style.polished[-1][1], "error")

            # Subsequent load resets role back to muted and repolishes.
            dialog._load()
            self.assertEqual(dialog.status.property("role"), "muted")
            self.assertEqual(len(style.unpolished), unpolish_before + 2)
            self.assertEqual(len(style.polished), polish_before + 2)
            self.assertEqual(style.polished[-1][1], "muted")
            _drain(dialog)
            dialog.buttons.rejected.emit()


if __name__ == "__main__":
    unittest.main()
