"""A temporary PyMOL handle for editing one chain centroid."""

from math import radians, tan
from uuid import uuid4

from pymol import cmd
from pymol.Qt import QtCore
from pymol.gui import get_qtwindow

from pymolplugins.core.pymol_display import display_updates


MARKER_PREFIX = "_pp_rfd4_centroid_"
_EVENT = getattr(QtCore.QEvent, "Type", QtCore.QEvent)
_BUTTON = getattr(QtCore.Qt, "MouseButton", QtCore.Qt)
_MODIFIER = getattr(QtCore.Qt, "KeyboardModifier", QtCore.Qt)


class CentroidMarker(QtCore.QObject):
    """Route placement gestures to the marker in the Qt molecular viewport."""

    position_changed = QtCore.Signal(tuple)
    finished = QtCore.Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.name = ""
        self._last_position = None
        self._viewport = None
        self._drag = None
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(90)
        self._timer.timeout.connect(self._follow)

    def start(self, xyz, chain):
        viewport = getattr(get_qtwindow(), "pymolwidget", None)
        if viewport is None:
            raise ValueError("当前 PyMOL 无可用的 3D 视窗，可直接输入 XYZ。")
        self.name = MARKER_PREFIX + uuid4().hex[:10]
        view = cmd.get_view()
        selected = set(cmd.get_names("selections", enabled_only=1))
        try:
            with display_updates(cmd):
                cmd.pseudoatom(self.name, pos=xyz, label=f"Centroid {chain}", color="yellow",
                               name="CTR", resn="CTR", vdw=0.75, state=1, quiet=1)
                cmd.show_as("spheres", self.name)
                cmd.show("labels", self.name)
                cmd.set("sphere_scale", 1.0, self.name)
                cmd.set("label_color", "yellow", self.name)
                self._last_position = self.position()
            viewport.installEventFilter(self)
            self._viewport = viewport
        except Exception:
            self.stop()
            raise
        finally:
            if cmd.get_view() != view:
                cmd.set_view(view, animate=0)
            for name in selected - set(cmd.get_names("selections", enabled_only=1)):
                cmd.enable(name)
        self._timer.start()

    def position(self):
        if not self.name or self.name not in cmd.get_names("objects"):
            return None
        xyz = cmd.get_coords(f"%{self.name}", state=1)
        return tuple(map(float, xyz[0])) if xyz is not None and len(xyz) == 1 else None

    def move(self, xyz):
        old = self.position()
        if old is None:
            return
        delta = tuple(value - previous for value, previous in zip(xyz, old))
        if any(abs(value) > 1e-6 for value in delta):
            cmd.translate(delta, f"%{self.name}", camera=0, state=1)
        self._last_position = self.position()

    def stop(self):
        if not self.name:
            return
        self._timer.stop()
        self._drag = None
        if self._viewport is not None:
            self._viewport.removeEventFilter(self)
            self._viewport = None
        name, self.name = self.name, ""
        cmd.delete(name)
        self._last_position = None
        self.finished.emit()

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind in (_EVENT.MouseButtonPress, _EVENT.MouseButtonDblClick):
            if (self._drag is None and event.modifiers() == _MODIFIER.ShiftModifier
                    and event.button() in (_BUTTON.MiddleButton, _BUTTON.RightButton)):
                self._drag = event.button(), event.pos()
                return True
        elif self._drag is not None:
            button, previous = self._drag
            if kind == _EVENT.MouseMove and event.buttons() & button:
                self._drag = button, event.pos()
                self._move_from_view(event.pos() - previous, button, watched.height())
                return True
            if kind == _EVENT.MouseButtonRelease and event.button() == button:
                self._drag = None
                return True
            if kind in (_EVENT.FocusOut, _EVENT.UngrabMouse, _EVENT.Hide) or (
                    kind == _EVENT.MouseMove and not event.buttons() & button):
                self._drag = None
        return False

    def _move_from_view(self, pixels, button, height):
        position = self.position()
        if position is None or not height or pixels.isNull():
            return
        view = cmd.get_view()
        depth = -view[11]
        if not cmd.get_setting_int("orthoscopic"):
            depth -= sum(view[3 * i + 2] * (value - view[12 + i]) for i, value in enumerate(position))
        pixels_to_angstroms = (2 * max(1., depth) * tan(radians(cmd.get_setting_float("field_of_view")) / 2)
                               / height)
        x = pixels.x() * pixels_to_angstroms
        y = -pixels.y() * pixels_to_angstroms
        delta = (x, y, 0.) if button == _BUTTON.MiddleButton else (0., 0., y)
        cmd.translate(delta, f"%{self.name}", camera=1, state=1)
        self._follow()

    def _follow(self):
        position = self.position()
        if position is None:
            self.stop()
        elif position != self._last_position:
            self._last_position = position
            self.position_changed.emit(position)
