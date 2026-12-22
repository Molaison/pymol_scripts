import importlib
import inspect
import json
import sys
import types
import unittest


class _Signal:
    def __init__(self):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, *args):
        for slot in list(self._slots):
            sig = inspect.signature(slot)
            params = list(sig.parameters.values())
            if any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params):
                slot(*args)
            else:
                positional = [p for p in params if p.kind in (
                    inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)]
                slot(*args[:len(positional)])


class _FakeWidget:
    def __init__(self, parent=None):
        self._parent = parent
        self._visible = True
        self._enabled = True
        self._focused = False
        self._modal = False
        self._props = {}
        self._tooltip = ""
        self._stylesheet = ""
        self._object_name = ""
        self._accessible_name = ""
        self._deleted = False
        self._signals_blocked = False
        self._layout = None
        self.shown_count = 0
        self.raised_count = 0
        self.activated_count = 0
        self.exec_count = 0
        self.closed_count = 0

    def setWindowTitle(self, title):
        self._title = title

    def setStyleSheet(self, style):
        self._stylesheet = style

    def resize(self, w, h):
        self._size = (w, h)

    def setMinimumSize(self, w, h):
        self._min_size = (w, h)

    def setMinimumWidth(self, w):
        self._min_width = w

    def setMaximumHeight(self, h):
        self._max_height = h

    def setFixedWidth(self, w):
        self._fixed_width = w

    def setProperty(self, name, value):
        self._props[name] = value

    def property(self, name):
        return self._props.get(name)

    def setToolTip(self, tip):
        self._tooltip = tip

    def setObjectName(self, name):
        self._object_name = name

    def setAccessibleName(self, name):
        self._accessible_name = name

    def setVisible(self, visible):
        self._visible = bool(visible)

    def isVisible(self):
        return self._visible

    def show(self):
        self._visible = True
        self.shown_count += 1

    def hide(self):
        self._visible = False

    def raise_(self):
        self.raised_count += 1

    def activateWindow(self):
        self.activated_count += 1

    def setModal(self, modal):
        self._modal = bool(modal)

    def isModal(self):
        return self._modal

    def setEnabled(self, enabled):
        self._enabled = bool(enabled)

    def isEnabled(self):
        return self._enabled

    def setFocus(self):
        self._focused = True

    def hasFocus(self):
        return self._focused

    def blockSignals(self, blocked):
        self._signals_blocked = bool(blocked)

    def deleteLater(self):
        self._deleted = True

    def close(self):
        event = _FakeCloseEvent()
        self.closeEvent(event)
        if event.accepted:
            self._visible = False
            self.closed_count += 1

    def closeEvent(self, event):
        event.accept()


class _FakeCloseEvent:
    def __init__(self):
        self.accepted = True

    def ignore(self):
        self.accepted = False

    def accept(self):
        self.accepted = True


class _FakeLayoutItem:
    def __init__(self, widget=None):
        self._widget = widget

    def widget(self):
        return self._widget


class _FakeLayout:
    SetFixedSize = 3

    def __init__(self, parent=None):
        self._items = []
        self._labels = {}
        if parent is not None:
            parent._layout = self

    def setSizeConstraint(self, _constraint):
        pass

    def setContentsMargins(self, *_args):
        pass

    def setSpacing(self, _spacing):
        pass

    def addWidget(self, widget, *_args):
        self._items.append(_FakeLayoutItem(widget))

    def addLayout(self, _layout, *_args):
        self._items.append(_FakeLayoutItem(None))

    def addStretch(self, *_args):
        self._items.append(_FakeLayoutItem(None))

    def addRow(self, label_or_widget, field=None):
        if field is not None:
            label = _FakeLabel(label_or_widget) if isinstance(label_or_widget, str) else label_or_widget
            self._labels[field] = label
            self._items.append(_FakeLayoutItem(label))
            if isinstance(field, _FakeWidget):
                self._items.append(_FakeLayoutItem(field))
        elif isinstance(label_or_widget, _FakeWidget):
            self._items.append(_FakeLayoutItem(label_or_widget))

    def labelForField(self, field):
        return self._labels[field]

    def count(self):
        return len(self._items)

    def takeAt(self, index):
        return self._items.pop(index)


class _FakeDialog(_FakeWidget):
    Accepted = 1
    Rejected = 0

    def __init__(self, parent=None):
        super().__init__(parent)
        self._result = 0

    def exec_(self):
        self.exec_count += 1
        return self._result

    def accept(self):
        self._result = self.Accepted
        self.hide()

    def reject(self):
        self._result = self.Rejected
        self.hide()

    def done(self, result):
        self._result = result
        self.hide()


class _FakeLabel(_FakeWidget):
    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._text = str(text)

    def setText(self, text):
        self._text = str(text)

    def text(self):
        return self._text

    def setWordWrap(self, _wrap):
        pass

    def setTextFormat(self, _fmt):
        pass


class _FakeLineEdit(_FakeWidget):
    Password = 2

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._text = str(text)
        self.textEdited = _Signal()
        self.editingFinished = _Signal()

    def setText(self, text):
        self._text = str(text)

    def text(self):
        return self._text

    def clear(self):
        self._text = ""

    def setEchoMode(self, _mode):
        pass

    def setPlaceholderText(self, _text):
        pass

    def edit_text(self, text):
        self._text = str(text)
        if not self._signals_blocked:
            self.textEdited.emit(self._text)


class _FakePlainTextEdit(_FakeWidget):
    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._text = str(text)
        self.textChanged = _Signal()

    def setPlainText(self, text):
        self._text = str(text)
        if not self._signals_blocked:
            self.textChanged.emit()

    def toPlainText(self):
        return self._text

    def clear(self):
        self.setPlainText("")

    def setPlaceholderText(self, _text):
        pass


class _FakeButton(_FakeWidget):
    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._text = str(text)
        self._checkable = False
        self._checked = False
        self.clicked = _Signal()
        self.toggled = _Signal()

    def setText(self, text):
        self._text = str(text)

    def text(self):
        return self._text

    def setAutoDefault(self, _auto):
        pass

    def setCheckable(self, checkable):
        self._checkable = bool(checkable)

    def setChecked(self, checked):
        changed = self._checked != bool(checked)
        self._checked = bool(checked)
        if changed and not self._signals_blocked:
            self.toggled.emit(self._checked)

    def isChecked(self):
        return self._checked

    def setToolButtonStyle(self, _style):
        pass

    def setArrowType(self, _arrow):
        pass

    def click(self):
        if not self._enabled:
            return
        if self._checkable:
            self.setChecked(not self._checked)
        self.clicked.emit()


class _FakeComboBox(_FakeWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._items = []
        self._index = -1
        self._editable = False
        self._line_edit = _FakeLineEdit()
        self.currentIndexChanged = _Signal()

    def addItem(self, text, data=None):
        self._items.append((str(text), data))
        if self._index < 0:
            self._index = 0
            self._line_edit.setText(str(text))

    def addItems(self, texts):
        for text in texts:
            self.addItem(text, None)

    def insertSeparator(self, _index):
        pass

    def clear(self):
        self._items = []
        self._index = -1
        self._line_edit.setText("")

    def count(self):
        return len(self._items)

    def findData(self, data):
        for i, (_text, value) in enumerate(self._items):
            if value == data:
                return i
        return -1

    def setCurrentIndex(self, index):
        if index < 0 or index >= len(self._items):
            return
        changed = self._index != index
        self._index = index
        self._line_edit.setText(self._items[index][0])
        if changed and not self._signals_blocked:
            self.currentIndexChanged.emit(index)

    def currentIndex(self):
        return self._index

    def currentData(self):
        if 0 <= self._index < len(self._items):
            return self._items[self._index][1]
        return None

    def currentText(self):
        if self._editable:
            return self._line_edit.text()
        if 0 <= self._index < len(self._items):
            return self._items[self._index][0]
        return ""

    def setCurrentText(self, text):
        self._line_edit.setText(str(text))

    def setEditable(self, editable):
        self._editable = bool(editable)

    def lineEdit(self):
        return self._line_edit


class _FakeListItem:
    def __init__(self, text, parent=None):
        self._text = text
        self._data = {}
        self._flags = 0
        self._check_state = 0
        if parent is not None:
            parent._items.append(self)

    def setData(self, role, value):
        self._data[role] = value

    def data(self, role):
        return self._data.get(role)

    def flags(self):
        return self._flags

    def setFlags(self, flags):
        self._flags = flags

    def setCheckState(self, state):
        self._check_state = state

    def checkState(self):
        return self._check_state


class _FakeListWidget(_FakeWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._items = []

    def count(self):
        return len(self._items)

    def item(self, index):
        return self._items[index]

    def clear(self):
        self._items = []


class _FakeProgressBar(_FakeWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._min = 0
        self._max = 100
        self._text_visible = True

    def setRange(self, minimum, maximum):
        self._min = minimum
        self._max = maximum

    def minimum(self):
        return self._min

    def maximum(self):
        return self._max

    def setTextVisible(self, visible):
        self._text_visible = bool(visible)


class _FakeScrollArea(_FakeWidget):
    def setWidgetResizable(self, _resizable):
        pass

    def setFrameShape(self, _shape):
        pass

    def setWidget(self, widget):
        self._widget = widget


class _FakeDialogButtonBox(_FakeWidget):
    Save = 1
    Cancel = 2

    def __init__(self, _buttons=0, parent=None):
        super().__init__(parent)
        self.accepted = _Signal()
        self.rejected = _Signal()


class _FakeTimer:
    def __init__(self, _parent=None):
        self.timeout = _Signal()
        self.active = False
        self.interval = 0
        self.single_shot = False

    def setSingleShot(self, single_shot):
        self.single_shot = bool(single_shot)

    def setInterval(self, ms):
        self.interval = ms

    def start(self, ms=None):
        if ms is not None:
            self.interval = ms
        self.active = True

    def stop(self):
        self.active = False


class _FakeProcess:
    FailedToStart = 0
    instances = []

    def __init__(self, _parent=None):
        self.started = _Signal()
        self.finished = _Signal()
        self.errorOccurred = _Signal()
        self.writes = []
        self.closed_write = False
        self.deleted = False
        self.started_with = None
        self._stdout = b""
        _FakeProcess.instances.append(self)

    def start(self, program, arguments):
        self.started_with = (program, list(arguments))

    def write(self, data):
        self.writes.append(data)

    def closeWriteChannel(self):
        self.closed_write = True

    def readAllStandardOutput(self):
        return self._stdout

    def deleteLater(self):
        self.deleted = True


class _FakeSettings:
    NoError = 0

    def __init__(self, store):
        self._store = store
        self._group = ""

    def beginGroup(self, group):
        self._group = group

    def _key(self, name):
        return f"{self._group}/{name}" if self._group else name

    def value(self, name, default=""):
        return self._store.get(self._key(name), default)

    def setValue(self, name, value):
        self._store[self._key(name)] = value

    def sync(self):
        pass

    def status(self):
        return self.NoError


class _FakeCmd:
    def __init__(self):
        self.chains_by_obj = {"cand_1": ["A", "B"], "cand_2": ["C", "D"]}
        self.atoms_by_obj = {"cand_1": 120, "cand_2": 80}

    def get_chains(self, selection):
        for obj, chains in self.chains_by_obj.items():
            if f"({obj})" in selection:
                return list(chains)
        return []

    def count_atoms(self, obj):
        return self.atoms_by_obj.get(obj, 0)

    def get_names(self, _mode="objects"):
        return list(self.atoms_by_obj.keys())


class _FakeViewLayers(_FakeWidget):
    def set_view(self, view):
        self.view = view

    def arguments(self):
        return {}


class _FakePanel:
    def __init__(self):
        self.step_cmd_edit = _FakePlainTextEdit("")
        self._bucket_inputs = {"Good": _FakePlainTextEdit(""), "Bad": _FakePlainTextEdit("")}
        self.apply_calls = []
        self.apply_succeeds = True

    def _apply_commands_and_view(self, *, confirmed=False):
        self.apply_calls.append(confirmed)
        return self.apply_succeeds


class AIWidgetsTests(unittest.TestCase):
    def setUp(self):
        _FakeProcess.instances = []
        self._saved_modules = {}
        self.settings_store = {}
        self.fake_cmd = _FakeCmd()
        self.confirm_calls = []
        self.current_ctx = {
            "object": "cand_1",
            "selection": "cand_1",
            "index": "0",
            "count": "2",
            "file": "/tmp/cand_1.pdb",
            "entry_id": "row-1",
            "row_number": "1",
            "label": "quality",
            "reference_object": "",
            "review_objects": {},
        }

        qt_core = types.SimpleNamespace(
            Qt=types.SimpleNamespace(
                UserRole=32,
                ItemIsUserCheckable=16,
                Checked=2,
                Unchecked=0,
                ToolButtonTextBesideIcon=2,
                DownArrow=2,
                RightArrow=4,
                PlainText=0,
            ),
            QTimer=_FakeTimer,
            QProcess=_FakeProcess,
            QSettings=types.SimpleNamespace(NoError=0),
        )
        qt_widgets = types.SimpleNamespace(
            QDialog=_FakeDialog,
            QWidget=_FakeWidget,
            QFrame=type("_FakeFrame", (_FakeWidget,), {"NoFrame": 0}),
            QVBoxLayout=_FakeLayout,
            QHBoxLayout=_FakeLayout,
            QFormLayout=_FakeLayout,
            QComboBox=_FakeComboBox,
            QLineEdit=_FakeLineEdit,
            QPlainTextEdit=_FakePlainTextEdit,
            QCheckBox=_FakeButton,
            QPushButton=_FakeButton,
            QToolButton=_FakeButton,
            QLabel=_FakeLabel,
            QDialogButtonBox=_FakeDialogButtonBox,
            QListWidget=_FakeListWidget,
            QListWidgetItem=_FakeListItem,
            QProgressBar=_FakeProgressBar,
            QScrollArea=_FakeScrollArea,
            QLayout=_FakeLayout,
        )

        def _fake_confirm(*args, **kwargs):
            self.confirm_calls.append((args, kwargs))
            return False

        stubs = {
            "pymol": types.SimpleNamespace(cmd=self.fake_cmd, Qt=types.SimpleNamespace(QtCore=qt_core, QtWidgets=qt_widgets)),
            "pymol.Qt": types.SimpleNamespace(QtCore=qt_core, QtWidgets=qt_widgets),
            "pymolplugins.ui.interactions": types.SimpleNamespace(confirm_destructive=_fake_confirm),
            "pymolplugins.ui.tokens": types.SimpleNamespace(
                get_theme=lambda: types.SimpleNamespace(status_error_fg="#982e36", status_info_fg="#2854ab")
            ),
            "pymolplugins.annotation.panel_style": types.SimpleNamespace(workspace_style=lambda: ""),
            "pymolplugins.annotation.view_controls": types.SimpleNamespace(ViewLayers=_FakeViewLayers),
            "pymolplugins.host.workspace": types.SimpleNamespace(window_settings=lambda: _FakeSettings(self.settings_store)),
            "pymolplugins.annotation.command_templates": types.SimpleNamespace(
                CORE_VIEW_PRESETS=("review_fixed_view", "ppi_surface"),
                VIEW_PRESETS={"review_fixed_view": "Fixed camera", "ppi_surface": "Interface surface"},
                viewing_preset=lambda name, obj, _cmd, **_kw: (
                    (["show cartoon, {object}", "color cyan, {object}"], "Preset ready")
                    if name == "review_fixed_view"
                    else (["show surface, {object}"], "Surface ready")
                ),
            ),
            "pymolplugins.annotation.ai_commands": types.SimpleNamespace(
                SCHEMA="pymol_command_draft_v1",
                build_prompt=lambda steps, objects, ctx: "prompt",
                output_schema=lambda steps: {"steps": list(steps)},
                parse_draft=lambda text, steps, ctx, _cmd, local_presets=False: {
                    item["step_id"]: "\n".join(item["commands"])
                    for item in json.loads(text)["steps"]
                },
            ),
            "pymolplugins.annotation.plugin": types.SimpleNamespace(_configured_steps=lambda: []),
        }
        for name, mod in stubs.items():
            self._saved_modules[name] = sys.modules.get(name)
            sys.modules[name] = mod

        self._saved_modules["pymolplugins.annotation.ai_widgets"] = sys.modules.pop("pymolplugins.annotation.ai_widgets", None)
        self.ai_widgets = importlib.import_module("pymolplugins.annotation.ai_widgets")
        self.ai_widgets._SESSION_API_KEY = ""
        self.ai_widgets.current_context = lambda _panel: dict(self.current_ctx)

    def tearDown(self):
        for name, old in self._saved_modules.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old

    def test_connection_dialog_keeps_key_on_same_host_edit_and_clears_on_host_change(self):
        self.settings_store["ai_commands/mode"] = "custom"
        self.settings_store["ai_commands/base_url"] = "https://api.example.org/v1"
        self.settings_store["ai_commands/model"] = "gpt-test"
        self.settings_store["ai_commands/api"] = "responses"
        self.ai_widgets._SESSION_API_KEY = "sk-secret-value"

        dlg = self.ai_widgets.AIConnectionDialog(None)
        self.assertEqual(dlg.key.text(), "sk-secret-value")
        self.assertFalse(dlg.key_notice.isVisible())

        # Same-host path/slash edit keeps API key intact
        dlg.base_url.edit_text("https://api.example.org/v1/")
        dlg.base_url.editingFinished.emit()
        self.assertEqual(dlg.key.text(), "sk-secret-value")
        self.assertFalse(dlg.key_notice.isVisible())
        dlg.save()
        self.assertTrue(dlg.saved)
        self.assertEqual(self.ai_widgets._SESSION_API_KEY, "sk-secret-value")

        # Changing to a different host clears key and shows inline notice
        dlg2 = self.ai_widgets.AIConnectionDialog(None)
        dlg2.base_url.edit_text("https://other.example.com/v1")
        dlg2.base_url.editingFinished.emit()
        self.assertEqual(dlg2.key.text(), "")
        self.assertTrue(dlg2.key_notice.isVisible())
        self.assertEqual(dlg2.key_notice.text(), "Host changed · Re-enter API key for this host")
        self.assertNotIn("sk-secret-value", dlg2.key_notice.text())

        # Entering new key hides notice and allows saving
        dlg2.key.edit_text("sk-new-host-key")
        self.assertFalse(dlg2.key_notice.isVisible())
        dlg2.save()
        self.assertTrue(dlg2.saved)
        self.assertEqual(self.ai_widgets._SESSION_API_KEY, "sk-new-host-key")

    def test_connection_dialog_save_blocks_host_change_without_editing_finished(self):
        self.settings_store["ai_commands/mode"] = "custom"
        self.settings_store["ai_commands/base_url"] = "https://api.example.org/v1"
        self.settings_store["ai_commands/model"] = "gpt-test"
        self.settings_store["ai_commands/api"] = "responses"
        self.ai_widgets._SESSION_API_KEY = "sk-secret-value"

        dlg = self.ai_widgets.AIConnectionDialog(None)
        dlg.base_url.setText("https://different.example.net/v1")
        dlg.save()
        self.assertFalse(dlg.saved)
        self.assertEqual(dlg.key.text(), "")
        self.assertTrue(dlg.key_notice.isVisible())
        self.assertIn("Host changed", dlg.error.text())
        self.assertNotIn("sk-secret-value", dlg.error.text())

    def test_modeless_lifecycle_persists_state_across_close_and_mode_switch(self):
        panel = _FakePanel()
        self.ai_widgets.show_ai_commands(panel, preset=False)
        dlg = panel.ai_dialog
        self.assertFalse(dlg.isModal())
        self.assertEqual(dlg.exec_count, 0)
        self.assertEqual(dlg.shown_count, 1)
        self.assertEqual(dlg.raised_count, 1)
        self.assertEqual(dlg.activated_count, 1)
        self.assertTrue(dlg.request_edit.hasFocus())

        dlg.request_edit.setPlainText("Color chain A blue\nShow sticks on ligands")
        dlg.triggers.item(1).setCheckState(2)  # Checked
        # Pick a valid preset and edit preview
        dlg.preset_combo.setCurrentIndex(1)
        dlg.preview_editors["on_open"].setPlainText("show cartoon, {object}\n# custom edit")

        # Closing via reject() or closeEvent() hides without discarding
        dlg.reject()
        self.assertFalse(dlg.isVisible())
        dlg.show()
        dlg.close()
        self.assertFalse(dlg.isVisible())
        self.assertEqual(dlg.closed_count, 0)

        # Reopening reuses the exact same instance and preserves all draft state
        self.ai_widgets.show_ai_commands(panel, preset=False)
        self.assertIs(panel.ai_dialog, dlg)
        self.assertTrue(dlg.isVisible())
        self.assertTrue(dlg.request_edit.hasFocus())
        self.assertEqual(dlg.request_edit.toPlainText(), "Color chain A blue\nShow sticks on ligands")
        self.assertEqual(dlg.triggers.item(1).checkState(), 2)
        self.assertIn("# custom edit", dlg.preview_editors["on_open"].toPlainText())

        # Switching to preset mode preserves prompt and preview
        self.ai_widgets.show_ai_commands(panel, preset=True)
        self.assertTrue(dlg.generation_toggle.isVisible())
        self.assertFalse(dlg.generation_controls.isVisible())
        self.assertEqual(dlg.request_edit.toPlainText(), "Color chain A blue\nShow sticks on ligands")
        self.assertIn("# custom edit", dlg.preview_editors["on_open"].toPlainText())

        # Explicit discard clears prompt and previews
        dlg.discard_draft()
        self.assertEqual(dlg.request_edit.toPlainText(), "")
        self.assertEqual(dlg.preview_editors, {})
        self.assertFalse(dlg.insert_button.isEnabled())
        self.assertFalse(dlg.apply_view_button.isEnabled())

    def test_live_progress_elapsed_timer_cancel_and_panel_close_dispose(self):
        panel = _FakePanel()
        self.ai_widgets.show_ai_commands(panel, preset=False)
        dlg = panel.ai_dialog
        dlg.request_edit.setPlainText("Show cartoon")
        self.assertFalse(dlg.progress.isVisible())
        self.assertEqual((dlg.progress.minimum(), dlg.progress.maximum()), (0, 0))

        dlg.generate()
        proc = dlg.process
        self.assertIsNotNone(proc)
        self.assertTrue(dlg.progress.isVisible())
        self.assertTrue(dlg.elapsed_timer.active)
        self.assertEqual(dlg.elapsed_timer.interval, 1000)
        self.assertTrue(dlg.deadline.active)
        self.assertEqual(dlg.deadline.interval, 135000)
        self.assertIn("0s / 135s", dlg.status.text())

        for _ in range(3):
            dlg.elapsed_timer.timeout.emit()
        self.assertIn("3s / 135s", dlg.status.text())

        # Hiding during generation does NOT cancel the running process
        dlg.reject()
        self.assertIs(dlg.process, proc)
        self.assertEqual(proc.writes, [])

        # Cancel stops timers, hides progress, restores controls, leaves editors untouched
        dlg.cancel()
        self.assertIsNone(dlg.process)
        self.assertIn(b"cancel\n", proc.writes)
        self.assertFalse(dlg.progress.isVisible())
        self.assertFalse(dlg.elapsed_timer.active)
        self.assertFalse(dlg.deadline.active)
        self.assertTrue(dlg.generate_button.isEnabled())
        self.assertFalse(dlg.cancel_button.isEnabled())
        self.assertEqual(panel.step_cmd_edit.toPlainText(), "")

        # Dispose on panel close cancels any active process and closes dialog
        dlg.generate()
        proc2 = dlg.process
        dlg.dispose()
        self.assertIsNone(dlg.process)
        self.assertIn(b"cancel\n", proc2.writes)
        self.assertFalse(dlg.elapsed_timer.active)
        self.assertEqual(dlg.closed_count, 1)

    def test_local_preset_auto_preview_and_direct_apply_without_modal(self):
        panel = _FakePanel()
        self.ai_widgets.show_ai_commands(panel, preset=True)
        dlg = panel.ai_dialog

        # Auto-populated when preset_combo selected index 1
        self.assertTrue(dlg.draft_local_presets)
        self.assertIn("on_open", dlg.preview_editors)
        self.assertIn("show cartoon, {object}", dlg.preview_editors["on_open"].toPlainText())
        self.assertEqual(dlg.apply_view_button.text(), "Apply and view")

        # Manual edit prevents auto-overwrite when combo changes
        dlg.preview_editors["on_open"].setPlainText("show cartoon, {object}\ncolor salmon, {object}")
        dlg.preset_combo.setCurrentIndex(2)
        self.assertIn("color salmon, {object}", dlg.preview_editors["on_open"].toPlainText())

        # Apply and view on local preset applies directly without modal prompt
        dlg.insert(execute=True)
        self.assertEqual(self.confirm_calls, [])
        self.assertFalse(dlg.confirm_bar.isVisible())
        self.assertEqual(panel.apply_calls, [True])
        self.assertIn("color salmon, {object}", panel.step_cmd_edit.toPlainText())
        self.assertEqual(dlg.status.text(), "Commands applied and view updated")

    def test_ai_draft_requires_explicit_inline_confirmation_and_validates_context(self):
        panel = _FakePanel()
        self.ai_widgets.show_ai_commands(panel, preset=False)
        dlg = panel.ai_dialog
        dlg.context = dict(self.current_ctx)
        dlg.request_steps = {"on_open": ""}
        payload = json.dumps({"schema": "pymol_command_draft_v1", "steps": [
            {"step_id": "on_open", "commands": ["show sticks, {object}"]}
        ]})
        dlg.receive_response({"text": payload, "provider": "custom", "model": "gpt-test"})
        self.assertFalse(dlg.draft_local_presets)
        self.assertEqual(dlg.apply_view_button.text(), "Apply and view…")

        # First click opens inline confirmation bar without executing or locking viewport
        dlg.insert(execute=True)
        self.assertEqual(self.confirm_calls, [])
        self.assertTrue(dlg.confirm_bar.isVisible())
        self.assertTrue(dlg.confirm_cancel_button.hasFocus())
        self.assertEqual(panel.apply_calls, [])
        self.assertEqual(panel.step_cmd_edit.toPlainText(), "")

        # Cancelling inline bar leaves editors unchanged
        dlg.confirm_cancel_button.click()
        self.assertFalse(dlg.confirm_bar.isVisible())
        self.assertEqual(panel.step_cmd_edit.toPlainText(), "")

        # Confirming inline bar applies commands
        dlg.insert(execute=True)
        dlg.confirm_apply_button.click()
        self.assertFalse(dlg.confirm_bar.isVisible())
        self.assertEqual(panel.apply_calls, [True])
        self.assertEqual(panel.step_cmd_edit.toPlainText(), "show sticks, {object}")

        # Switching candidate refreshes chains via sync_context() and invalidates stale draft_context
        self.current_ctx["object"] = "cand_2"
        self.current_ctx["selection"] = "cand_2"
        dlg.sync_context()
        target_chains = [dlg.target_chain_combo._items[i][1] for i in range(dlg.target_chain_combo.count())]
        self.assertEqual(target_chains, [None, "C", "D"])

        dlg.insert(execute=False)
        self.assertIn("Structure or editors changed", dlg.status.text())
        self.assertFalse(dlg.confirm_bar.isVisible())


if __name__ == "__main__":
    unittest.main()
