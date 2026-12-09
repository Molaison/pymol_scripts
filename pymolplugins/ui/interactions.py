"""Shared anti-pattern interaction guards for all PymolPlugins Qt panels.

Provides reusable primitives that eliminate:
- Scroll Hijacking (wheel events on unfocused ComboBox/SpinBox inside scroll areas)
- Focus Stealing (restoring focus only while the panel's window is active)
- Modal Overuse (non-modal info/help dialogs that never freeze PyMOL's 3D viewport)
"""

from __future__ import annotations

from pymol.Qt import QtCore, QtWidgets


_WHEEL_GUARDED_TYPES = (
    QtWidgets.QComboBox,
    QtWidgets.QAbstractSpinBox,
    QtWidgets.QSlider,
)


class _WheelGuardFilter(QtCore.QObject):
    """Ignore wheel events on unfocused form controls so parent scroll areas scroll."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._forwarding = False

    @staticmethod
    def _control_has_focus(widget) -> bool:
        try:
            if widget.hasFocus():
                return True
            proxy = widget.focusProxy()
            return proxy is not None and proxy.hasFocus()
        except RuntimeError:
            return False

    def eventFilter(self, watched, event):
        if event.type() == QtCore.QEvent.Wheel and not self._control_has_focus(watched):
            event.ignore()
            if not self._forwarding:
                scroll_target = self._enclosing_scroll_viewport(watched)
                if scroll_target is not None:
                    self._forwarding = True
                    try:
                        QtWidgets.QApplication.sendEvent(scroll_target, event)
                    finally:
                        self._forwarding = False
            return True
        return super().eventFilter(watched, event)

    @staticmethod
    def _enclosing_scroll_viewport(widget):
        parent = widget.parentWidget()
        while parent is not None:
            if isinstance(parent, QtWidgets.QAbstractScrollArea):
                return parent.viewport()
            parent = parent.parentWidget()
        return None


def install_wheel_guard(root: QtWidgets.QWidget) -> int:
    """Protect form inputs under *root* against accidental scroll-wheel mutation.

    Sets ``StrongFocus`` on every matching ``QComboBox``, ``QAbstractSpinBox``,
    and ``QSlider`` under *root* (including *root* itself) and installs a shared
    event filter so wheel events pass through to enclosing ``QScrollArea`` views
    unless the user explicitly clicked/tabbed into the control.
    """
    guard = getattr(root, "_pp_wheel_guard", None)
    if guard is None:
        guard = _WheelGuardFilter(root)
        root._pp_wheel_guard = guard
    targets = []
    if isinstance(root, _WHEEL_GUARDED_TYPES):
        targets.append(root)
    # Query each Qt type individually for PySide2/PySide6 compatibility
    # (PySide rejects a tuple of types in QObject.findChildren).
    for cls in _WHEEL_GUARDED_TYPES:
        targets.extend(root.findChildren(cls))
    count = 0
    for widget in targets:
        if getattr(widget, "_pp_wheel_guarded", False):
            continue
        widget.setFocusPolicy(QtCore.Qt.StrongFocus)
        widget.installEventFilter(guard)
        widget._pp_wheel_guarded = True
        count += 1
    return count


def safe_restore_focus(
    owner: QtWidgets.QWidget,
    target: QtWidgets.QWidget | None,
    *,
    fallback: QtWidgets.QWidget | None = None,
    previous_focus: QtWidgets.QWidget | None = None,
) -> bool:
    """Restore keyboard focus inside *owner* without stealing focus from PyMOL.

    Focus is moved only when:
    1. *owner*'s top-level window is currently active (user did not switch back
       to the PyMOL 3D viewport, console, or another window), AND
    2. Current focus is either ``None`` (dropped because a button was disabled),
       already lives inside *owner*, OR *previous_focus* lived inside *owner*
       immediately before disabling a control caused Qt to eject focus to a
       sibling widget in the same host window (e.g., docked workspaces).
    """
    try:
        if owner is None or not owner.isVisible():
            return False
        window = owner.window()
        if window is None or not window.isActiveWindow():
            return False
    except RuntimeError:
        return False
    focused = QtWidgets.QApplication.focusWidget()
    had_owner_focus = False
    if previous_focus is not None:
        try:
            had_owner_focus = previous_focus is owner or owner.isAncestorOf(previous_focus)
        except RuntimeError:
            had_owner_focus = False
    try:
        focus_inside_owner = (
            focused is None or focused is owner or owner.isAncestorOf(focused)
        )
    except RuntimeError:
        focus_inside_owner = False
    if not focus_inside_owner and not had_owner_focus:
        return False
    chosen = None
    for candidate in (target, fallback):
        if candidate is None:
            continue
        try:
            if candidate.isVisible() and candidate.isEnabled():
                chosen = candidate
                break
        except RuntimeError:
            continue
    if chosen is None:
        return False
    chosen.setFocus()
    return True


def close_non_modal_info(parent: QtWidgets.QWidget | None) -> None:
    """Close any non-modal info dialogs tracked on *parent*."""
    if parent is None:
        return
    tracked = getattr(parent, "_pp_info_boxes", None)
    if not isinstance(tracked, dict):
        return
    for box in list(tracked.values()):
        try:
            box.close()
        except RuntimeError:
            pass
    tracked.clear()


def show_non_modal_info(
    parent: QtWidgets.QWidget | None,
    title: str,
    text: str,
) -> QtWidgets.QMessageBox:
    """Display an informational message without blocking PyMOL's 3D viewport.

    Uses a non-modal ``QMessageBox`` (reusing any open instance with the same
    title on *parent* to avoid duplicate windows) so users can inspect 3D
    structures while reading guidance.
    """
    tracked = None
    if parent is not None:
        tracked = getattr(parent, "_pp_info_boxes", None)
        if not isinstance(tracked, dict):
            tracked = {}
            parent._pp_info_boxes = tracked
        existing = tracked.get(title)
        if existing is not None:
            try:
                existing.setText(text)
                existing.show()
                existing.raise_()
                return existing
            except RuntimeError:
                tracked.pop(title, None)
    box = QtWidgets.QMessageBox(parent)
    box.setWindowTitle(title)
    box.setIcon(QtWidgets.QMessageBox.Information)
    box.setText(text)
    box.setStandardButtons(QtWidgets.QMessageBox.Ok)
    box.setModal(False)
    box.setAttribute(QtCore.Qt.WA_DeleteOnClose, True)
    if tracked is not None:
        tracked[title] = box
        box.destroyed.connect(
            lambda _obj=None, _t=tracked, _k=title, _b=box: (
                _t.pop(_k, None) if _t.get(_k) is _b else None
            )
        )
    box.show()
    box.raise_()
    return box


def confirm_destructive(
    parent: QtWidgets.QWidget | None,
    title: str,
    summary: str,
    *,
    confirm_text: str,
    cancel_text: str = "Cancel",
    detail: str = "",
) -> bool:
    """Ask explicit confirmation for a destructive action with verb button and Cancel default."""
    box = QtWidgets.QMessageBox(parent)
    box.setWindowTitle(title)
    box.setIcon(QtWidgets.QMessageBox.Warning)
    box.setText(str(summary))
    if detail:
        box.setInformativeText(str(detail))
    cancel_btn = box.addButton(cancel_text, QtWidgets.QMessageBox.RejectRole)
    confirm_btn = box.addButton(confirm_text, QtWidgets.QMessageBox.DestructiveRole)
    box.setDefaultButton(cancel_btn)
    box.setEscapeButton(cancel_btn)
    box.exec_()
    return box.clickedButton() is confirm_btn


def set_inline_validity(
    widget: QtWidgets.QWidget | None,
    valid: bool,
    message: str = "",
) -> None:
    """Update non-blocking inline validation state and accessible hint on an input widget."""
    if widget is None:
        return
    desired = "false" if valid else "true"
    if widget.property("invalid") != desired:
        widget.setProperty("invalid", desired)
        style = widget.style()
        if style is not None:
            style.unpolish(widget)
            style.polish(widget)
    base_tip = widget.property("_pp_base_tooltip")
    if base_tip is None:
        base_tip = widget.toolTip() or ""
        widget.setProperty("_pp_base_tooltip", base_tip)
    if not valid and message:
        widget.setToolTip(str(message))
        widget.setAccessibleDescription(str(message))
    else:
        widget.setToolTip(str(base_tip))
        widget.setAccessibleDescription("")


__all__ = [
    "close_non_modal_info",
    "confirm_destructive",
    "install_wheel_guard",
    "safe_restore_focus",
    "set_inline_validity",
    "show_non_modal_info",
]
