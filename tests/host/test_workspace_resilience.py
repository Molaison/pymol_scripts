"""Unit tests for responsive dock constraints, resilient workspace settings, and batch entry."""

import importlib
import sys
import types
import unittest
from unittest import mock
import warnings


class _FakeSignal:
    def __init__(self):
        self._callbacks = []

    def connect(self, cb):
        self._callbacks.append(cb)

    def disconnect(self, cb):
        if cb in self._callbacks:
            self._callbacks.remove(cb)

    def emit(self, *args, **kwargs):
        for cb in list(self._callbacks):
            cb(*args, **kwargs)


class _FakeQSize:
    def __init__(self, width=0, height=0):
        self._w = int(width)
        self._h = int(height)

    def width(self):
        return self._w

    def height(self):
        return self._h

    def expandedTo(self, other):
        return _FakeQSize(max(self._w, other.width()), max(self._h, other.height()))

    def boundedTo(self, other):
        return _FakeQSize(min(self._w, other.width()), min(self._h, other.height()))

    def __add__(self, other):
        return _FakeQSize(self._w + other.width(), self._h + other.height())

    def __eq__(self, other):
        return isinstance(other, _FakeQSize) and (self._w, self._h) == (other._w, other._h)


class _FakeQPoint:
    def __init__(self, x=0, y=0):
        self._x = int(x)
        self._y = int(y)

    def x(self):
        return self._x

    def y(self):
        return self._y


class _FakeQRect:
    def __init__(self, *args):
        if len(args) == 4:
            self._x, self._y, self._w, self._h = map(int, args)
        elif len(args) == 2:
            self._x, self._y = args[0].x(), args[0].y()
            self._w, self._h = args[1].width(), args[1].height()
        else:
            self._x = self._y = self._w = self._h = 0

    def x(self):
        return self._x

    def y(self):
        return self._y

    def left(self):
        return self._x

    def top(self):
        return self._y

    def right(self):
        return self._x + self._w - 1

    def bottom(self):
        return self._y + self._h - 1

    def width(self):
        return self._w

    def height(self):
        return self._h

    def size(self):
        return _FakeQSize(self._w, self._h)

    def center(self):
        return _FakeQPoint(self._x + self._w // 2, self._y + self._h // 2)

    def adjusted(self, dx1, dy1, dx2, dy2):
        return _FakeQRect(self._x + dx1, self._y + dy1, self._w - dx1 + dx2, self._h - dy1 + dy2)

    def contains(self, other):
        return (
            other.left() >= self.left()
            and other.top() >= self.top()
            and other.right() <= self.right()
            and other.bottom() <= self.bottom()
        )


class _FakeQByteArray(bytes):
    def __new__(cls, data=b""):
        return super().__new__(cls, data)


class _FakeQObject:
    def __init__(self, parent=None):
        self._parent = parent
        self._object_name = ""

    def setObjectName(self, name):
        self._object_name = name

    def objectName(self):
        return self._object_name

    def deleteLater(self):
        pass


class _FakeQTimer(_FakeQObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.timeout = _FakeSignal()
        self.single_shot = False
        self.active = False

    def setSingleShot(self, val):
        self.single_shot = val

    def start(self, _ms=0):
        self.active = True

    def stop(self):
        self.active = False


class _FakeQWidget(_FakeQObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._min_size = _FakeQSize(440, 420)
        self._size = _FakeQSize(560, 720)
        self._pos = _FakeQPoint(0, 0)
        self._visible = True
        self._title = "Workspace"

    def windowTitle(self):
        return self._title

    def minimumSize(self):
        return self._min_size

    def minimumWidth(self):
        return self._min_size.width()

    def setMinimumSize(self, size):
        self._min_size = size

    def size(self):
        return self._size

    def width(self):
        return self._size.width()

    def height(self):
        return self._size.height()

    def resize(self, *args):
        if len(args) == 1:
            self._size = args[0]
        else:
            self._size = _FakeQSize(args[0], args[1])

    def pos(self):
        return self._pos

    def move(self, *args):
        if len(args) == 1:
            self._pos = args[0]
        else:
            self._pos = _FakeQPoint(args[0], args[1])

    def frameGeometry(self):
        return _FakeQRect(self._pos.x(), self._pos.y(), self._size.width(), self._size.height())

    def isVisible(self):
        return self._visible

    def show(self):
        self._visible = True

    def raise_(self):
        pass

    def activateWindow(self):
        pass

    def setParent(self, parent):
        self._parent = parent

    def close(self):
        return True

    def windowHandle(self):
        return None


class _FakeQDockWidget(_FakeQWidget):
    def __init__(self, title="", parent=None):
        super().__init__(parent)
        self._title = title
        self._floating = False
        self._widget = None
        self.topLevelChanged = _FakeSignal()
        self.dockLocationChanged = _FakeSignal()
        self._restore_ok = True

    def setAllowedAreas(self, _areas):
        pass

    def setWidget(self, widget):
        self._widget = widget

    def setFloating(self, floating):
        self._floating = bool(floating)

    def isFloating(self):
        return self._floating

    def restoreGeometry(self, _data):
        return self._restore_ok

    def saveGeometry(self):
        return _FakeQByteArray(b"geom")

    def closeEvent(self, _event):
        pass


class _FakeStatusBar:
    def __init__(self):
        self.messages = []

    def showMessage(self, msg, timeout=0):
        self.messages.append((msg, timeout))


class _FakeMainWindow(_FakeQWidget):
    def __init__(self, width=1280, height=800, viewport_width=None):
        super().__init__()
        self.resize(width, height)
        self._viewport = _FakeQWidget(self)
        self._viewport.resize(viewport_width if viewport_width is not None else width, height)
        self._viewport.setMinimumSize(_FakeQSize(320, 180))
        self._docks = []
        self._dock_areas = {}
        self._corners = {0: 1, 1: 2}
        self._filters = []
        self._status_bar = _FakeStatusBar()
        self.resized_docks = []

    def centralWidget(self):
        return self._viewport

    def findChildren(self, cls):
        return [d for d in self._docks if isinstance(d, cls)]

    def addDockWidget(self, area, dock, _orientation=None):
        if dock not in self._docks:
            self._docks.append(dock)
        self._dock_areas[dock] = area

    def removeDockWidget(self, dock):
        if dock in self._docks:
            self._docks.remove(dock)
        self._dock_areas.pop(dock, None)

    def dockWidgetArea(self, dock):
        return self._dock_areas.get(dock, 1)

    def tabifyDockWidget(self, _other, _dock):
        pass

    def resizeDocks(self, docks, sizes, _orientation):
        self.resized_docks.append((list(docks), list(sizes)))
        for dock, width in zip(docks, sizes):
            dock.resize(width, dock.height())

    def corner(self, c):
        return self._corners.get(c, 1)

    def setCorner(self, c, area):
        self._corners[c] = area

    def installEventFilter(self, flt):
        self._filters.append(flt)

    def removeEventFilter(self, flt):
        if flt in self._filters:
            self._filters.remove(flt)

    def statusBar(self):
        return self._status_bar


class _FakeSettings:
    def __init__(self, data=None, status=0, fail_sync=False):
        self._data = dict(data or {})
        self._status = status
        self._fail_sync = fail_sync
        self._group = ""

    def beginGroup(self, group):
        self._group = group

    def value(self, key, default=None):
        return self._data.get(key, default)

    def setValue(self, key, value):
        self._data[key] = value

    def sync(self):
        if self._fail_sync:
            self._status = 1

    def status(self):
        return self._status

    def fileName(self):
        return "/tmp/fake-Workspaces.ini"


def _build_fake_qt_modules():
    qt_core = types.ModuleType("QtCore")
    qt_core.QObject = _FakeQObject
    qt_core.QTimer = _FakeQTimer
    qt_core.QSize = _FakeQSize
    qt_core.QPoint = _FakeQPoint
    qt_core.QRect = _FakeQRect
    qt_core.QByteArray = _FakeQByteArray
    qt_core.QEvent = types.SimpleNamespace(Resize=14)
    qt_core.QSettings = types.SimpleNamespace(NoError=0, AccessError=1, IniFormat=1, UserScope=0)
    qt_core.Qt = types.SimpleNamespace(
        LeftDockWidgetArea=1,
        RightDockWidgetArea=2,
        BottomLeftCorner=0,
        BottomRightCorner=1,
        Horizontal=1,
        DockWidgetArea=int,
    )

    qt_gui = types.ModuleType("QtGui")
    qt_gui.QActionGroup = object

    class _FakeQApp:
        def __init__(self):
            self.aboutToQuit = _FakeSignal()

        @classmethod
        def instance(cls):
            return cls._inst

        @classmethod
        def screenAt(cls, _pt):
            return cls._screen

        @classmethod
        def primaryScreen(cls):
            return cls._screen

        @classmethod
        def screens(cls):
            return [cls._screen]

    _FakeQApp._inst = _FakeQApp()
    _FakeQApp._screen = types.SimpleNamespace(availableGeometry=lambda: _FakeQRect(0, 0, 1920, 1080))

    qt_widgets = types.ModuleType("QtWidgets")
    qt_widgets.QWidget = _FakeQWidget
    qt_widgets.QDockWidget = _FakeQDockWidget
    qt_widgets.QMainWindow = _FakeMainWindow
    qt_widgets.QToolButton = type("QToolButton", (_FakeQWidget,), {"InstantPopup": 2})
    qt_widgets.QApplication = _FakeQApp
    qt_widgets.QMessageBox = types.SimpleNamespace(
        critical=mock.Mock(side_effect=AssertionError("Modal QMessageBox.critical must not be called"))
    )

    pymol_mod = types.ModuleType("pymol")
    pymol_mod.__path__ = []
    pymol_qt = types.ModuleType("pymol.Qt")
    pymol_qt.QtCore = qt_core
    pymol_qt.QtGui = qt_gui
    pymol_qt.QtWidgets = qt_widgets
    pymol_mod.Qt = pymol_qt
    return {"pymol": pymol_mod, "pymol.Qt": pymol_qt}


def _make_content(min_dock_width=440):
    content = _FakeQWidget()
    content.minimum_dock_width = min_dock_width
    content.window_mode_button = types.SimpleNamespace(
        bind=mock.Mock(),
        refresh=mock.Mock(),
        unbind=mock.Mock(),
    )
    return content


class WorkspaceResilienceTests(unittest.TestCase):
    def setUp(self):
        self._saved_modules = {
            name: sys.modules.get(name)
            for name in (
                "pymol",
                "pymol.Qt",
                "pymolplugins.host.workspace",
                "pymolplugins.ui.interactions",
                "pymolplugins.host.ui_icons",
            )
        }
        fake_qt = _build_fake_qt_modules()
        sys.modules.update(fake_qt)
        interactions = types.ModuleType("pymolplugins.ui.interactions")
        interactions.close_non_modal_info = mock.Mock()
        sys.modules["pymolplugins.ui.interactions"] = interactions
        ui_icons = types.ModuleType("pymolplugins.host.ui_icons")
        ui_icons.set_tool_icon = mock.Mock()
        sys.modules["pymolplugins.host.ui_icons"] = ui_icons
        sys.modules.pop("pymolplugins.host.workspace", None)
        self.ws = importlib.import_module("pymolplugins.host.workspace")

    def tearDown(self):
        for name, mod in self._saved_modules.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod

    def test_dock_width_constants_lowered(self):
        self.assertEqual(self.ws._MINIMUM_DOCK_WIDTH, 440)
        self.assertEqual(self.ws._DEFAULT_DOCK_WIDTH, 560)

    def test_default_mode_falls_back_to_floating_on_narrow_windows_viewport(self):
        narrow = _FakeMainWindow(width=700, viewport_width=700)
        wide = _FakeMainWindow(width=1280, viewport_width=1280)
        with mock.patch.object(sys, "platform", "win32"):
            self.assertEqual(self.ws._default_mode(narrow, 1, 440), "floating")
            self.assertEqual(self.ws._default_mode(wide, 1, 440), "docked")

    def test_corrupt_settings_fall_back_to_defaults_without_raising(self):
        bad = _FakeSettings(
            data={"dock_area": 999, "mode": "invalid", "dock_width": 0},
            status=1,
        )
        main = _FakeMainWindow(width=1280, viewport_width=1280)
        content = _make_content()
        with mock.patch.object(self.ws, "window_settings", return_value=bad):
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                panel = self.ws.PanelWindow(content, "structure_annotator", main)
        self.assertEqual(panel._dock_area, 1)
        self.assertEqual(panel.mode, "docked")
        self.assertEqual(panel._dock_width, 560)
        self.assertGreaterEqual(len(caught), 3)

    def test_invalid_floating_geometry_warns_and_falls_back(self):
        settings = _FakeSettings(
            data={
                "dock_area": 1,
                "mode": "floating",
                "dock_width": 560,
                "floating_geometry": _FakeQByteArray(b"corrupt"),
            }
        )
        main = _FakeMainWindow(width=1280)
        content = _make_content()
        content.resize(760, 720)
        with mock.patch.object(self.ws, "window_settings", return_value=settings):
            with mock.patch.object(_FakeQDockWidget, "restoreGeometry", return_value=False):
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter("always")
                    panel = self.ws.PanelWindow(content, "structure_annotator", main)
        self.assertEqual(panel.mode, "floating")
        self.assertEqual(panel.size(), _FakeQSize(760, 720))
        self.assertTrue(any("Invalid floating window geometry" in str(w.message) for w in caught))

    def test_persist_failure_uses_throttled_status_bar_warning(self):
        bad = _FakeSettings(data={"dock_area": 1, "mode": "docked", "dock_width": 560}, fail_sync=True)
        main = _FakeMainWindow(width=1280)
        content = _make_content()
        with mock.patch.object(self.ws, "window_settings", return_value=bad):
            panel = self.ws.PanelWindow(content, "structure_annotator", main)
        with mock.patch.object(self.ws.traceback, "print_exc"):
            with mock.patch.object(self.ws.time, "monotonic", side_effect=[100.0, 101.0, 106.0]):
                panel._persist()
                panel._persist()
                panel._persist()
        self.assertEqual(len(main.statusBar().messages), 2)
        self.assertIn("Could not save window settings", main.statusBar().messages[0][0])

    def test_main_window_resize_filter_adapts_dock_and_cleans_up_on_close(self):
        settings = _FakeSettings(data={"dock_area": 1, "mode": "docked", "dock_width": 700})
        main = _FakeMainWindow(width=1440)
        content = _make_content(min_dock_width=440)
        with mock.patch.object(self.ws, "window_settings", return_value=settings):
            panel = self.ws.PanelWindow(content, "structure_annotator", main)
        self.assertEqual(len(main._filters), 1)
        resize_filter = main._filters[0]

        # Narrow PyMOL to 760px: dock must shrink to 440px to keep 320px viewport.
        main.resize(760, 800)
        resize_event = types.SimpleNamespace(type=lambda: self.ws.QtCore.QEvent.Resize)
        resize_filter.eventFilter(main, resize_event)
        self.assertEqual(content.minimumSize().width(), 440)
        self.assertEqual(panel._dock_width, 440)

        # Closing removes the event filter from main_window.
        close_event = types.SimpleNamespace(ignore=mock.Mock())
        panel.closeEvent(close_event)
        self.assertEqual(main._filters, [])
        self.assertIsNone(panel._resize_filter)


class BatchEntryAndLayoutSourceTests(unittest.TestCase):
    def test_batch_entry_registered_in_top_level_menu_and_toolbar(self):
        from pathlib import Path

        src = Path(__file__).resolve().parents[2] / "pymolplugins" / "host" / "plugin.py"
        text = src.read_text(encoding="utf-8")
        self.assertIn(
            '("Batch processing…", "Batch", "Run batch commands across structure pairs or CSV tables", show_batch_processing_from_toolkit)',
            text,
        )

    def test_splitter_initial_proportions_and_save_button_width(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        layout_src = (root / "pymolplugins" / "annotation" / "panel_layout.py").read_text(encoding="utf-8")
        widgets_src = (root / "pymolplugins" / "annotation" / "review_widgets.py").read_text(encoding="utf-8")
        self.assertIn("panel.review_splitter.setSizes([380, 180])", layout_src)
        self.assertIn("self.save_button.setMinimumWidth(120)", widgets_src)

    def test_flow_layout_wraps_cleanly_at_440px_and_fits_single_row_at_760px(self):
        from pathlib import Path

        # Exercise _FlowLayout._do_layout directly using lightweight fakes
        src = (Path(__file__).resolve().parents[2] / "pymolplugins" / "annotation" / "panel_layout.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("class _FlowLayout(QtWidgets.QLayout):", src)
        self.assertIn("tools_layout = _FlowLayout(tools, spacing=4)", src)
        self.assertIn("toolbar = _FlowLayout(spacing=4)", src)

        class _FakeMargins:
            def left(self): return 0
            def top(self): return 0
            def right(self): return 0
            def bottom(self): return 0

        class _FakeItem:
            def __init__(self, width, height=28, hidden=False):
                self._size = _FakeQSize(width, height)
                self._hidden = hidden
                self.rect = None

            def widget(self):
                return types.SimpleNamespace(isHidden=lambda: self._hidden)

            def sizeHint(self):
                return self._size

            def minimumSize(self):
                return self._size

            def setGeometry(self, rect):
                self.rect = rect

        # Simulate 8 header buttons (~560px total) at 440px vs 760px
        items = [_FakeItem(w) for w in (60, 65, 60, 95, 90, 65, 55, 50)]
        items.append(_FakeItem(120, hidden=True))  # hidden button must be skipped

        class _FakeLayoutBase:
            def __init__(self, parent=None):
                pass
            def setContentsMargins(self, *args):
                pass
            def contentsMargins(self):
                return _FakeMargins()
            def setGeometry(self, rect):
                pass

        ns = {
            "QtCore": types.SimpleNamespace(QRect=_FakeQRect, QSize=_FakeQSize, QPoint=_FakeQPoint),
            "QtWidgets": types.SimpleNamespace(QLayout=_FakeLayoutBase),
        }
        start = src.index("class _FlowLayout(")
        end = src.index("\ndef build_panel(")
        exec(src[start:end], ns)
        flow = ns["_FlowLayout"](spacing=4)
        for item in items:
            flow.addItem(item)

        # Minimum width is the widest visible button (95px), never the sum (~560px)
        self.assertEqual(flow.minimumSize().width(), 95)

        # At 440px, buttons wrap cleanly onto 2 rows without exceeding 440px right edge
        h_narrow = flow.heightForWidth(440)
        flow.setGeometry(_FakeQRect(0, 0, 440, h_narrow))
        visible_items = [it for it in items if not it.widget().isHidden()]
        self.assertTrue(all(it.rect.right() < 440 for it in visible_items))
        self.assertGreater(len({it.rect.y() for it in visible_items}), 1)

        # At 760px, all 8 visible buttons sit on 1 compact row
        h_wide = flow.heightForWidth(760)
        flow.setGeometry(_FakeQRect(0, 0, 760, h_wide))
        self.assertEqual(len({it.rect.y() for it in visible_items}), 1)
        self.assertEqual(h_wide, 28)


if __name__ == "__main__":
    unittest.main()
