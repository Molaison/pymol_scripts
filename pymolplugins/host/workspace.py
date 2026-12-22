"""Native PyMOL hosts for persistent, dockable plugin workspaces."""

import os
import time
import traceback
import warnings

from pymol.Qt import QtCore, QtGui, QtWidgets

from pymolplugins.ui.interactions import close_non_modal_info

from .ui_icons import set_tool_icon


_MODES = {"docked": "Embedded in PyMOL", "floating": "Floating window"}
_FIT_MARGIN = 24
_DEFAULT_DOCK_WIDTH = 560
_MINIMUM_DOCK_WIDTH = 440
_MINIMUM_VIEWPORT_WIDTH = 320
_DEFAULT_FLOATING_SIZE = (960, 720)
_PERSIST_WARNING_INTERVAL = 5.0


def window_settings():
    """Return user settings, or the explicit INI file used by an isolated host."""
    path = os.environ.get("PYMOLPLUGINS_UI_SETTINGS")
    if path:
        return QtCore.QSettings(path, QtCore.QSettings.IniFormat)
    return QtCore.QSettings(QtCore.QSettings.IniFormat, QtCore.QSettings.UserScope,
                            "PymolPlugins", "Workspaces")


def _check_settings(settings):
    if settings.status() != QtCore.QSettings.NoError:
        raise OSError("Cannot read or save window settings: " + settings.fileName())


def _reserve_viewport(main_window):
    docks = [dock for dock in main_window.findChildren(PanelWindow)
             if not dock._closed and not dock.isFloating()]
    corners = getattr(main_window, "_pymolplugins_dock_corners", {})
    for corner, area in ((QtCore.Qt.BottomLeftCorner, QtCore.Qt.LeftDockWidgetArea),
                         (QtCore.Qt.BottomRightCorner, QtCore.Qt.RightDockWidgetArea)):
        if any(main_window.dockWidgetArea(dock) == area for dock in docks):
            if corner not in corners:
                corners[corner] = main_window.corner(corner)
            main_window.setCorner(corner, area)
        elif corner in corners:
            main_window.setCorner(corner, corners.pop(corner))
    main_window._pymolplugins_dock_corners = corners
    viewport = main_window.centralWidget()
    if viewport is None:
        return
    previous = getattr(main_window, "_pymolplugins_viewport_minimum", None)
    if docks:
        if previous is None:
            previous = viewport.minimumSize()
            main_window._pymolplugins_viewport_minimum = previous
        viewport.setMinimumSize(previous.expandedTo(QtCore.QSize(320, 180)))
    elif previous is not None:
        viewport.setMinimumSize(previous)
        del main_window._pymolplugins_viewport_minimum


def _default_mode(main_window, area, minimum_dock_width=_MINIMUM_DOCK_WIDTH):
    # A workspace can share an existing dock's tab without using more viewport width.
    for dock in main_window.findChildren(PanelWindow):
        if (not dock._closed and not dock.isFloating()
                and main_window.dockWidgetArea(dock) == area):
            return "docked"
    viewport = main_window.centralWidget()
    if viewport is not None:
        width = minimum_dock_width + max(_MINIMUM_VIEWPORT_WIDTH, viewport.minimumWidth())
        if viewport.width() < width:
            return "floating"
    return "docked"


class _MainWindowResizeFilter(QtCore.QObject):
    """Track main_window resize events so docked panels adapt their minimum and width."""

    def __init__(self, panel_window):
        super().__init__(panel_window)
        self._panel_window = panel_window

    def eventFilter(self, watched, event):
        panel = self._panel_window
        if (
            watched is panel.main_window
            and event.type() == QtCore.QEvent.Resize
            and not panel._closed
            and not panel._restoring
            and not panel.isFloating()
        ):
            panel._minimum_size()
            panel._fit_dock(force=False)
        return False


class WindowModeButton(QtWidgets.QToolButton):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.host = None
        self.setProperty("role", "icon")
        self.setFixedSize(34, 34)
        self.setAccessibleName("Window mode")
        self.setToolTip("Window mode")
        set_tool_icon(self, "window")
        self.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        menu = QtWidgets.QMenu(self)
        action_group_class = getattr(QtWidgets, "QActionGroup", None) or QtGui.QActionGroup
        self.mode_group = action_group_class(self)
        self.mode_group.setExclusive(True)
        self.actions_by_mode = {}
        for mode, title in _MODES.items():
            action = menu.addAction(title)
            action.setCheckable(True)
            self.mode_group.addAction(action)
            action.triggered.connect(lambda _checked=False, value=mode: self.host.set_mode(value))
            self.actions_by_mode[mode] = action
        menu.addSeparator()
        self.fit_action = menu.addAction("Fit to screen")
        self.fit_action.setToolTip("Restore a usable panel size and keep it on screen")
        self.fit_action.triggered.connect(
            lambda _checked=False: self.host is not None and self.host.fit_to_view()
        )
        self.fit_action.setEnabled(False)
        self.setMenu(menu)
        self.setEnabled(False)

    def bind(self, host):
        self.host = host
        host.topLevelChanged.connect(self.refresh)
        self.setEnabled(True)
        self.fit_action.setEnabled(True)
        self.refresh()

    def refresh(self, *args):
        for mode, action in self.actions_by_mode.items():
            action.setChecked(mode == self.host.mode)
        self.setToolTip("Window mode: " + _MODES[self.host.mode])

    def unbind(self):
        self.host.topLevelChanged.disconnect(self.refresh)
        self.host = None
        self.setEnabled(False)
        self.fit_action.setEnabled(False)


class PanelWindow(QtWidgets.QDockWidget):
    def __init__(self, content, key, main_window, mode=None):
        self._restoring, self._closed, self._closing = True, False, False
        self._content_closed = False
        self._persist_warning_at = -_PERSIST_WARNING_INTERVAL
        self._resize_filter = None
        self.content, self.main_window, self.key = content, main_window, key
        self.settings = window_settings()
        self.settings.beginGroup(key)
        self._dock_area = self._read_dock_area()
        self._minimum_dock_width = getattr(content, "minimum_dock_width", _MINIMUM_DOCK_WIDTH)
        selected_mode = self._read_mode(mode, main_window)
        self._dock_width = self._read_dock_width()
        self._floating_geometry = self.settings.value("floating_geometry", QtCore.QByteArray())
        self._floating_position = self.settings.value("floating_position", None)
        if self.settings.status() != QtCore.QSettings.NoError:
            warnings.warn(
                "Cannot read window settings (%s); using defaults." % self.settings.fileName(),
                RuntimeWarning,
                stacklevel=2,
            )
        super().__init__(content.windowTitle(), main_window)
        self._floating_minimum = content.minimumSize()
        self._floating_size = content.size()
        self._save_timer = QtCore.QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(self._persist)
        QtWidgets.QApplication.instance().aboutToQuit.connect(self._persist)
        self.setObjectName("PymolPlugins_" + key)
        self.setAllowedAreas(QtCore.Qt.LeftDockWidgetArea | QtCore.Qt.RightDockWidgetArea)
        self.setWidget(content)
        content.workspace_window = self
        self.main_window.addDockWidget(self._dock_area, self, QtCore.Qt.Horizontal)
        self._resize_filter = _MainWindowResizeFilter(self)
        self.main_window.installEventFilter(self._resize_filter)
        self.topLevelChanged.connect(self._native_mode_changed)
        self.dockLocationChanged.connect(self._dock_location_changed)
        content.window_mode_button.bind(self)
        self._apply_mode(selected_mode)
        self._restoring = False

    def _read_dock_area(self):
        default_area = int(QtCore.Qt.LeftDockWidgetArea)
        raw = self.settings.value("dock_area", default_area)
        try:
            area = int(raw)
        except (TypeError, ValueError):
            warnings.warn(
                "Invalid workspace dock area %r for %s; falling back to LeftDockWidgetArea."
                % (raw, self.key),
                RuntimeWarning,
                stacklevel=3,
            )
            return QtCore.Qt.LeftDockWidgetArea
        if area not in (int(QtCore.Qt.LeftDockWidgetArea), int(QtCore.Qt.RightDockWidgetArea)):
            warnings.warn(
                "Invalid workspace dock area %r for %s; falling back to LeftDockWidgetArea."
                % (area, self.key),
                RuntimeWarning,
                stacklevel=3,
            )
            return QtCore.Qt.LeftDockWidgetArea
        return QtCore.Qt.DockWidgetArea(area)

    def _read_mode(self, explicit_mode, main_window):
        selected_mode = explicit_mode if explicit_mode is not None else self.settings.value("mode")
        if selected_mode is None:
            return _default_mode(main_window, self._dock_area, self._minimum_dock_width)
        if selected_mode not in _MODES:
            warnings.warn(
                "Invalid workspace mode %r for %s; falling back to default mode."
                % (selected_mode, self.key),
                RuntimeWarning,
                stacklevel=3,
            )
            return _default_mode(main_window, self._dock_area, self._minimum_dock_width)
        return selected_mode

    def _read_dock_width(self):
        raw = self.settings.value("dock_width", _DEFAULT_DOCK_WIDTH)
        try:
            width = int(raw)
        except (TypeError, ValueError):
            warnings.warn(
                "Invalid workspace dock width %r for %s; falling back to %d."
                % (raw, self.key, _DEFAULT_DOCK_WIDTH),
                RuntimeWarning,
                stacklevel=3,
            )
            return _DEFAULT_DOCK_WIDTH
        if width <= 0:
            warnings.warn(
                "Non-positive workspace dock width %r for %s; falling back to %d."
                % (width, self.key, _DEFAULT_DOCK_WIDTH),
                RuntimeWarning,
                stacklevel=3,
            )
            return _DEFAULT_DOCK_WIDTH
        return width

    @property
    def mode(self):
        return "floating" if self.isFloating() else "docked"

    def _tabify(self):
        for other in self.main_window.findChildren(PanelWindow):
            if (other is not self and not other._closed and not other.isFloating()
                    and self.main_window.dockWidgetArea(other) == self._dock_area):
                self.main_window.tabifyDockWidget(other, self)
                break

    def _minimum_size(self):
        if self.isFloating():
            size = self._floating_minimum
        else:
            dock_limit = max(1, self.main_window.width() - _MINIMUM_VIEWPORT_WIDTH)
            size = QtCore.QSize(min(self._minimum_dock_width, dock_limit), 440)
        self.content.setMinimumSize(size)
        _reserve_viewport(self.main_window)

    def _available_geometry(self):
        handle = self.windowHandle()
        screen = handle.screen() if handle is not None else None
        screen = screen or QtWidgets.QApplication.screenAt(
            self.frameGeometry().center()
        )
        main_handle = self.main_window.windowHandle()
        screen = screen or (main_handle.screen() if main_handle is not None else None)
        screen = screen or QtWidgets.QApplication.primaryScreen()
        return screen.availableGeometry()

    def _maximum_client_size(self):
        available = self._available_geometry()
        frame = self.frameGeometry()
        frame_width = max(0, frame.width() - self.width())
        frame_height = max(0, frame.height() - self.height())
        return QtCore.QSize(
            max(1, available.width() - frame_width - _FIT_MARGIN),
            max(1, available.height() - frame_height - _FIT_MARGIN),
        )

    @staticmethod
    def _bounded_size(size, minimum, maximum):
        minimum = QtCore.QSize(
            min(minimum.width(), maximum.width()),
            min(minimum.height(), maximum.height()),
        )
        return size.expandedTo(minimum).boundedTo(maximum)

    def _dock_width_limit(self):
        return max(1, self.main_window.width() - _MINIMUM_VIEWPORT_WIDTH)

    def _fit_dock(self, force=False):
        limit = self._dock_width_limit()
        minimum = min(self._minimum_dock_width, limit)
        preferred = min(max(self._floating_minimum.width(), _DEFAULT_DOCK_WIDTH), limit)
        current = self.width() if self.isVisible() and self.width() > 0 else self._dock_width
        if not force and minimum <= current <= limit:
            return False
        target = preferred if force else min(max(current, minimum), limit)
        self._dock_width = target
        self.main_window.resizeDocks([self], [target], QtCore.Qt.Horizontal)
        return True

    def _move_within(self, available):
        frame = self.frameGeometry()
        x = max(available.left(), min(frame.x(), available.right() - frame.width() + 1))
        y = max(available.top(), min(frame.y(), available.bottom() - frame.height() + 1))
        if (x, y) != (frame.x(), frame.y()):
            self.move(x, y)

    def _fit_floating(self, force=False):
        available = self._available_geometry()
        maximum = self._maximum_client_size()
        minimum = self._floating_minimum
        current = self.size()
        target = self._bounded_size(current, minimum, maximum)
        if force:
            target = self._bounded_size(
                current.expandedTo(self._floating_size).expandedTo(
                    QtCore.QSize(*_DEFAULT_FLOATING_SIZE)
                ),
                minimum,
                maximum,
            )
        elif target == current and available.contains(self.frameGeometry()):
            return False
        self.resize(target)
        self._move_within(available)
        return True

    def _fit_view(self, force=False):
        if self.isFloating():
            return self._fit_floating(force)
        return self._fit_dock(force)

    def _apply_mode(self, mode):
        self.setFloating(mode == "floating")
        self._minimum_size()
        if self.isFloating():
            self._restore_floating_geometry()
        else:
            self._tabify()
            self.main_window.resizeDocks([self], [self._dock_width], QtCore.Qt.Horizontal)
        self.content.window_mode_button.refresh()

    def _restore_floating_geometry(self):
        if not self._floating_geometry:
            self.resize(self._floating_size)
            return
        restored = False
        try:
            restored = bool(self.restoreGeometry(self._floating_geometry))
        except Exception:
            traceback.print_exc()
        if not restored:
            warnings.warn(
                "Invalid floating window geometry for %s; falling back to default size."
                % self.key,
                RuntimeWarning,
                stacklevel=2,
            )
            self._floating_geometry = QtCore.QByteArray()
            self.resize(self._floating_size)
            return
        if self._floating_position is None:
            return
        frame = self.frameGeometry()
        bounds = QtCore.QRect(self._floating_position, frame.size())
        # Windows can change dock frame margins; keep an available saved position exact.
        if any(screen.availableGeometry().contains(bounds) for screen in QtWidgets.QApplication.screens()):
            self.move(self._floating_position)
            return
        available = self._available_geometry()
        # Qt can restore the client area while leaving the native title bar off-screen.
        x = max(available.left(), min(frame.x(), available.right() - frame.width() + 1))
        y = max(available.top(), min(frame.y(), available.bottom() - frame.height() + 1))
        self.move(x, y)

    def set_mode(self, mode):
        if mode not in _MODES:
            raise ValueError("Invalid workspace mode: %r" % mode)
        if mode != self.mode:
            self._capture_geometry()
            self._restoring = True
            try:
                self._apply_mode(mode)
            finally:
                self._restoring = False
        self.present()
        self._persist(capture=False)

    def fit_to_view(self):
        """Restore a usable size without replacing a valid manual geometry."""
        self._restoring = True
        try:
            changed = self._fit_view(force=True)
        finally:
            self._restoring = False
        if changed:
            if self.isFloating():
                self._capture_geometry()
            self._persist(capture=False)
        return changed

    def present(self):
        self.content.show()
        self.show()
        self._fit_view(force=False)
        self.raise_()
        (self if self.isFloating() else self.main_window).activateWindow()

    def _native_mode_changed(self, floating):
        if not self._restoring and not self._closed:
            self._minimum_size()
            self._fit_view(force=False)
            self._save_timer.start(250)

    def _dock_location_changed(self, area):
        if area in (QtCore.Qt.LeftDockWidgetArea, QtCore.Qt.RightDockWidgetArea):
            self._dock_area = area
            if not self._restoring and not self._closed:
                _reserve_viewport(self.main_window)
                self._save_timer.start(250)

    def _capture_geometry(self):
        if self.isFloating():
            self._floating_geometry = self.saveGeometry()
            self._floating_position = self.pos()
        elif self.isVisible():
            self._dock_width = self.width()

    def _geometry_changed(self):
        if not self._restoring and not self._closed:
            self._capture_geometry()
            self._save_timer.start(250)

    def moveEvent(self, event):
        super().moveEvent(event)
        self._geometry_changed()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._geometry_changed()

    def save_preferences(self, capture=True):
        self._save_timer.stop()
        if capture:
            self._capture_geometry()
        self.settings.setValue("mode", self.mode)
        self.settings.setValue("dock_area", int(self._dock_area))
        self.settings.setValue("dock_width", self._dock_width)
        if self._floating_geometry:
            self.settings.setValue("floating_geometry", self._floating_geometry)
            self.settings.setValue("floating_position", self._floating_position)
        self.settings.sync()
        _check_settings(self.settings)

    def _notice_parent(self):
        """Return a surviving parent widget so notices outlive PanelWindow.closeEvent."""
        candidate = getattr(self, "main_window", None)
        if candidate is not None and candidate is not self:
            try:
                candidate.objectName()
                if isinstance(candidate, QtWidgets.QWidget):
                    return candidate
            except RuntimeError:
                pass
        try:
            from pymol.gui import get_qtwindow

            host_window = get_qtwindow()
            if (
                host_window is not None
                and host_window is not self
                and isinstance(host_window, QtWidgets.QWidget)
            ):
                return host_window
        except Exception:
            pass
        return None

    def _persist(self, capture=True):
        if self._closed:
            return
        try:
            self.save_preferences(capture)
        except Exception as exc:
            traceback.print_exc()
            now = time.monotonic()
            if now - self._persist_warning_at >= _PERSIST_WARNING_INTERVAL:
                self._persist_warning_at = now
                status_bar = None
                main_window = getattr(self, "main_window", None)
                if main_window is not None:
                    try:
                        status_bar = main_window.statusBar()
                    except RuntimeError:
                        status_bar = None
                if status_bar is not None:
                    status_bar.showMessage(
                        f"Could not save window settings: {exc}", 8000
                    )

    def closeEvent(self, event):
        if not self._content_closed:
            self._closing = True
            try:
                accepted = self.content.close()
            finally:
                self._closing = False
            if not accepted:
                event.ignore()
                return
        self._persist()
        close_non_modal_info(self)
        self._closed = True
        if self._resize_filter is not None:
            try:
                self.main_window.removeEventFilter(self._resize_filter)
            except RuntimeError:
                pass
            self._resize_filter = None
        self.main_window.removeDockWidget(self)
        _reserve_viewport(self.main_window)
        self.content.window_mode_button.unbind()
        self.content.workspace_window = None
        # Preserve QWidget.close() semantics for callers still holding the content.
        self.content.setParent(None)
        self.content = None
        super().closeEvent(event)
        self.deleteLater()


def show_workspace(content, key, mode=None):
    """Show one content instance in the actual PyMOL desktop window."""
    from pymol.gui import get_qtwindow

    host = getattr(content, "workspace_window", None)
    if host is None:
        main_window = get_qtwindow()
        if not isinstance(main_window, QtWidgets.QMainWindow):
            raise RuntimeError("Open the PyMOL Qt main window before opening this workspace.")
        host = PanelWindow(content, key, main_window, mode)
    elif mode is not None:
        host.set_mode(mode)
    host.present()
    return content


def workspace_closed(content):
    """Finish the host only after its content's close guards accepted closure."""
    host = getattr(content, "workspace_window", None)
    if host is not None:
        host._content_closed = True
        if not host._closing:
            host.close()
