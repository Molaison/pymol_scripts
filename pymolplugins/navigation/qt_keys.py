"""Track PyMOL's viewport focus proxy and route keys to the active navigator."""
import sys


def scene_key_target(window, widget):
    """A click in the viewport can leave Qt keyboard focus in the command line."""
    if window is None:
        return False
    if widget is window:
        widget = window.focusWidget() or window
    viewport = getattr(window, "pymolwidget", None)
    if widget is viewport or widget is window:
        return True
    if widget is getattr(window, "lineedit", None):
        dispatcher = getattr(window, "_pp_navigation_keys", None)
        return bool(dispatcher and dispatcher.scene_clicked)
    return viewport is not None and viewport.isAncestorOf(widget)


def install_qt_navigation_keys():
    """Install one inert-unless-bound dispatcher on the existing PyMOL window."""
    host_module = sys.modules.get("pmg_qt.pymol_qt_gui")
    window = getattr(host_module, "window", None)
    if window is None or getattr(window, "_pp_navigation_keys", None) is not None:
        return
    from pymol.Qt import QtCore

    lineedit = getattr(window, "lineedit", None)
    viewport = getattr(window, "pymolwidget", None)
    keys = getattr(QtCore.Qt, "Key", QtCore.Qt)
    modifiers = getattr(QtCore.Qt, "KeyboardModifier", QtCore.Qt)
    events = getattr(QtCore.QEvent, "Type", QtCore.QEvent)

    class NavigationKeys(QtCore.QObject):
        scene_clicked = False

        def console_edited(self, _text):
            self.scene_clicked = False

        def eventFilter(self, watched, event):
            if event.type() == events.MouseButtonPress:
                self.scene_clicked = watched is viewport
            elif event.type() == events.FocusIn and watched is lineedit:
                self.scene_clicked = False
            if event.type() not in (events.ShortcutOverride, events.KeyPress):
                return False
            if watched is lineedit and lineedit.text() and not self.scene_clicked:
                return False
            if event.key() not in (keys.Key_Left, keys.Key_Right):
                return False
            modifier = event.modifiers()
            if modifier not in (modifiers.NoModifier, modifiers.ControlModifier):
                return False
            name = "left" if event.key() == keys.Key_Left else "right"
            if modifier == modifiers.ControlModifier:
                name = "CTRL-" + name
            action = self.navigation_action(name)
            if action is not None:
                event.accept()
                if event.type() == events.KeyPress:
                    action()
                return True
            if event.type() != events.KeyPress or watched is not lineedit or not self.scene_clicked:
                return False
            # PyMOL's viewport can give keyboard focus to the console. Route
            # scene-origin arrows through the usual native dispatch in that case.
            window.keyPressEvent(event)
            event.accept()
            return True

        @staticmethod
        def navigation_action(name):
            navigation = sys.modules.get("pymolplugins.navigation.commands")
            controller = getattr(navigation, "_CONTROLLER", None)
            if controller is None or not controller.keys_bound:
                return None
            if navigation.cmd.key_mappings.get(name) != controller.installed_key_mappings.get(name):
                return None
            callbacks = {
                "left": navigation.pp_nav_prev, "right": navigation.pp_nav_next,
                "CTRL-left": navigation.pp_nav_prev_batch,
                "CTRL-right": navigation.pp_nav_next_batch,
            }
            return callbacks[name]

    dispatcher = NavigationKeys(window)
    for widget in (lineedit, viewport):
        if widget is not None:
            widget.installEventFilter(dispatcher)
    if lineedit is not None:
        lineedit.textEdited.connect(dispatcher.console_edited)
    window._pp_navigation_keys = dispatcher

