import importlib
import importlib.util
import sys
import types
import unittest
from unittest import mock


class _FakeSignal:
    def __init__(self, *args, **kwargs):
        self._callbacks = []

    def connect(self, callback):
        self._callbacks.append(callback)

    def emit(self, *args, **kwargs):
        for callback in list(self._callbacks):
            callback(*args, **kwargs)

    def __getitem__(self, _item):
        return self


class _FakeModelIndex:
    def __init__(self, values=(), row=-1):
        self._values = tuple(values)
        self._row = int(row)

    def isValid(self):
        return 0 <= self._row < len(self._values)

    def row(self):
        return self._row

    def data(self):
        if not self.isValid():
            return None
        return self._values[self._row]


class _FakeStringListModel:
    def __init__(self, values=(), parent=None):
        self._values = list(values)
        self._parent = parent

    def setStringList(self, values):
        self._values = list(values)

    def rowCount(self):
        return len(self._values)

    def index(self, row, column=0):
        if column != 0 or not (0 <= row < len(self._values)):
            return _FakeModelIndex()
        return _FakeModelIndex(self._values, row)


class _FakeObject:
    def __init__(self, parent=None):
        self._parent = parent
        self._filters = []

    def installEventFilter(self, filt):
        self._filters.append(filt)

    def eventFilter(self, obj, event):
        return False

    def _dispatch_event(self, event):
        for filt in reversed(self._filters):
            if filt.eventFilter(self, event):
                return True
        return self._handle_event(event)

    def _handle_event(self, event):
        return False


class _FakePopup(_FakeObject):
    def __init__(self, completer):
        super().__init__()
        self._completer = completer
        self._visible = False
        self._current = _FakeModelIndex()

    def isVisible(self):
        return self._visible

    def show(self):
        self._visible = True

    def hide(self):
        self._visible = False

    def currentIndex(self):
        return self._current

    def setCurrentIndex(self, index):
        self._current = index

    def _handle_event(self, event):
        if event.type() != _FakeEvent.KeyPress:
            return False
        model = self._completer.completionModel()
        count = model.rowCount()
        if count <= 0:
            return False
        key = event.key()
        if key == _FakeQt.Key_Down:
            if not self._current.isValid():
                self._current = model.index(0, 0)
            elif self._current.row() + 1 < count:
                self._current = model.index(self._current.row() + 1, 0)
            return True
        if key == _FakeQt.Key_Up:
            if not self._current.isValid():
                self._current = model.index(count - 1, 0)
            elif self._current.row() > 0:
                self._current = model.index(self._current.row() - 1, 0)
            return True
        return False


class _FakeCompleter:
    PopupCompletion = 0

    def __init__(self, parent=None):
        self._parent = parent
        self._model = _FakeStringListModel()
        self._popup = _FakePopup(self)
        self._widget = None
        self.activated = _FakeSignal()

    def setModel(self, model):
        self._model = model

    def completionModel(self):
        return self._model

    def setCompletionMode(self, mode):
        self._mode = mode

    def setMaxVisibleItems(self, count):
        self._max_items = count

    def setCaseSensitivity(self, sensitivity):
        self._case = sensitivity

    def setWidget(self, widget):
        self._widget = widget

    def setCompletionPrefix(self, prefix):
        self._prefix = prefix

    def popup(self):
        return self._popup

    def complete(self, rect=None):
        self._popup.show()


class _FakeLineEdit(_FakeObject):
    def __init__(self, text=""):
        super().__init__()
        self._text = text
        self._focused = True
        self.textEdited = _FakeSignal()
        self.textChanged = _FakeSignal()

    def setCompleter(self, completer):
        self._native_completer = completer

    def hasFocus(self):
        return self._focused

    def setFocus(self):
        self._focused = True

    def text(self):
        return self._text

    def setText(self, value):
        self._text = str(value)
        self.textChanged.emit(self._text)

    def edit_text(self, value):
        self._text = str(value)
        self.textEdited.emit(self._text)


class _FakeEvent:
    KeyPress = 6

    def __init__(self, event_type, key):
        self._type = event_type
        self._key = key

    def type(self):
        return self._type

    def key(self):
        return self._key


class _FakeQt:
    CaseInsensitive = 0
    Key_Tab = 1
    Key_Return = 2
    Key_Enter = 3
    Key_Down = 4
    Key_Up = 5
    QueuedConnection = 0


class _FakeApplication:
    @staticmethod
    def instance():
        return None

    @staticmethod
    def activeWindow():
        return None

    @staticmethod
    def sendEvent(receiver, event):
        return receiver._dispatch_event(event)


def _load_plugin_with_fake_qt():
    qt_core = types.SimpleNamespace(
        Qt=_FakeQt,
        QEvent=_FakeEvent,
        QModelIndex=_FakeModelIndex,
        QObject=_FakeObject,
        QRunnable=type("QRunnable", (), {}),
        QThreadPool=type("QThreadPool", (), {}),
        QCoreApplication=type("QCoreApplication", (), {"instance": staticmethod(lambda: None)}),
        QStringListModel=_FakeStringListModel,
        QTimer=type("QTimer", (), {}),
        QAbstractTableModel=type("QAbstractTableModel", (), {}),
        Signal=_FakeSignal,
        Slot=lambda *a, **k: (lambda fn: fn),
    )
    qt_widgets = types.SimpleNamespace(
        QApplication=_FakeApplication,
        QCompleter=_FakeCompleter,
    )
    for name in (
        "QCheckBox", "QComboBox", "QDialog", "QFileDialog", "QFormLayout",
        "QGridLayout", "QGroupBox", "QHBoxLayout", "QLabel", "QLineEdit",
        "QPlainTextEdit", "QPushButton", "QSpinBox", "QVBoxLayout", "QWidget",
    ):
        setattr(qt_widgets, name, type(name, (), {}))
    fake_pymol = types.ModuleType("pymol")
    fake_pymol.cmd = types.SimpleNamespace(
        extend=lambda *a, **k: None,
        get_object_list=lambda *a, **k: [],
    )
    fake_qt = types.ModuleType("pymol.Qt")
    fake_qt.QtCore = qt_core
    fake_qt.QtWidgets = qt_widgets
    fake_qt.QtGui = types.SimpleNamespace()
    fake_pymol.Qt = fake_qt
    fake_modules = {"pymol": fake_pymol, "pymol.Qt": fake_qt}
    if importlib.util.find_spec("numpy") is None:
        fake_modules["numpy"] = types.ModuleType("numpy")
    with mock.patch.dict(sys.modules, fake_modules):
        sys.modules.pop("pymolplugins.annotation.plugin", None)
        return importlib.import_module("pymolplugins.annotation.plugin")


class HistoryCompletionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._previous_plugin = sys.modules.get("pymolplugins.annotation.plugin")
        cls.plugin = _load_plugin_with_fake_qt()

    @classmethod
    def tearDownClass(cls):
        if cls._previous_plugin is None:
            sys.modules.pop("pymolplugins.annotation.plugin", None)
        else:
            sys.modules["pymolplugins.annotation.plugin"] = cls._previous_plugin

    def _make_binding(self, items, *, submit=None):
        widget = _FakeLineEdit()
        binding = self.plugin._HistoryCompletionBinding(
            widget,
            "csv_path",
            suggestions=lambda _query: list(items),
            submit=submit,
        )
        return widget, binding, binding.completer.popup()

    def test_passive_refresh_does_not_autoselect_row_zero_when_submit_is_set(self):
        submitted = []
        widget, binding, popup = self._make_binding(
            ["/data/first.csv", "/data/second.csv"],
            submit=lambda: submitted.append(widget.text()),
        )
        widget.edit_text("first")
        self.assertTrue(popup.isVisible())
        self.assertFalse(popup.currentIndex().isValid())
        self.assertEqual(submitted, [])

    def test_paste_then_enter_submits_pasted_path_without_overwriting(self):
        for key in (_FakeQt.Key_Return, _FakeQt.Key_Enter):
            submitted = []
            widget, _binding, popup = self._make_binding(
                ["/data/remote/wide scores.csv"],
                submit=lambda: submitted.append(widget.text()),
            )
            widget.edit_text("/data/remote")
            self.assertTrue(popup.isVisible())
            self.assertFalse(popup.currentIndex().isValid())
            consumed = widget._dispatch_event(_FakeEvent(_FakeEvent.KeyPress, key))
            self.assertTrue(consumed)
            self.assertFalse(popup.isVisible())
            self.assertEqual(widget.text(), "/data/remote")
            self.assertEqual(submitted, ["/data/remote"])

    def test_down_then_return_or_keypad_enter_accepts_item_then_second_enter_submits(self):
        for key in (_FakeQt.Key_Return, _FakeQt.Key_Enter):
            submitted = []
            widget, _binding, popup = self._make_binding(
                ["/data/first.csv", "/data/second.csv"],
                submit=lambda: submitted.append(widget.text()),
            )
            widget.edit_text("data")
            self.assertTrue(popup.isVisible())
            self.assertFalse(popup.currentIndex().isValid())

            self.assertTrue(widget._dispatch_event(_FakeEvent(_FakeEvent.KeyPress, _FakeQt.Key_Down)))
            self.assertEqual(popup.currentIndex().data(), "/data/first.csv")
            self.assertTrue(widget._dispatch_event(_FakeEvent(_FakeEvent.KeyPress, _FakeQt.Key_Down)))
            self.assertEqual(popup.currentIndex().data(), "/data/second.csv")

            self.assertTrue(widget._dispatch_event(_FakeEvent(_FakeEvent.KeyPress, key)))
            self.assertEqual(widget.text(), "/data/second.csv")
            self.assertFalse(popup.isVisible())
            self.assertEqual(submitted, [])
            self.assertTrue(widget.hasFocus())

            self.assertTrue(widget._dispatch_event(_FakeEvent(_FakeEvent.KeyPress, key)))
            self.assertEqual(submitted, ["/data/second.csv"])

    def test_popup_return_or_keypad_enter_falls_back_to_row_zero_without_submitting(self):
        for key in (_FakeQt.Key_Return, _FakeQt.Key_Enter):
            submitted = []
            widget, _binding, popup = self._make_binding(
                ["/data/remote/wide scores.csv"],
                submit=lambda: submitted.append(widget.text()),
            )
            widget.edit_text("wdscr")
            self.assertTrue(popup.isVisible())
            self.assertFalse(popup.currentIndex().isValid())
            self.assertTrue(popup._dispatch_event(_FakeEvent(_FakeEvent.KeyPress, key)))
            self.assertEqual(widget.text(), "/data/remote/wide scores.csv")
            self.assertFalse(popup.isVisible())
            self.assertEqual(submitted, [])

    def test_tab_accepts_highlighted_or_first_item_without_submitting(self):
        submitted = []
        widget, _binding, popup = self._make_binding(
            ["/data/first.csv", "/data/second.csv"],
            submit=lambda: submitted.append(widget.text()),
        )
        widget.edit_text("data")
        self.assertFalse(popup.currentIndex().isValid())
        self.assertTrue(widget._dispatch_event(_FakeEvent(_FakeEvent.KeyPress, _FakeQt.Key_Tab)))
        self.assertEqual(widget.text(), "/data/first.csv")
        self.assertFalse(popup.isVisible())
        self.assertEqual(submitted, [])

    def test_non_submit_binding_keeps_row_zero_selection_and_enter_acceptance(self):
        widget, _binding, popup = self._make_binding(
            ["alpha", "beta"],
            submit=None,
        )
        widget.edit_text("a")
        self.assertTrue(popup.isVisible())
        self.assertTrue(popup.currentIndex().isValid())
        self.assertEqual(popup.currentIndex().data(), "alpha")
        self.assertTrue(widget._dispatch_event(_FakeEvent(_FakeEvent.KeyPress, _FakeQt.Key_Return)))
        self.assertEqual(widget.text(), "alpha")
        self.assertFalse(popup.isVisible())


if __name__ == "__main__":
    unittest.main()
