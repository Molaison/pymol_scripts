"""Compatibility shim forwarding to canonical ``pymolplugins.ui.compare_scene``."""

import sys

_prior_active = globals().get("_active")
_prior_cls = globals().get("CompareScene")

from pymolplugins.ui import compare_scene as _canonical

if _prior_active is not None and _canonical._active is None:
    _canonical._active = _prior_active


def _rebind_legacy_class(cls, mod_name, canonical):
    # Closures keep non-empty co_freevars so hot_reload._patch_class does not
    # overwrite these rollback-safe delegators with old-module globals.
    def _owner():
        return sys.modules.get(mod_name, canonical)

    @property
    def _active_prop(self):
        return getattr(_owner(), "_active", None) is self

    def _start(self):
        mod = _owner()
        if self.active:
            return
        cur = getattr(mod, "_active", None)
        if cur is not None and getattr(cur, "active", True):
            cur.leave()
        mod._active = self
        self.names = set(canonical.cmd.get_names("objects"))
        self.molecules = self._molecules()
        self.timer.start(canonical._POLL_INTERVAL_MS)

    def _stop(self):
        mod = _owner()
        if self.active:
            mod._active = None
        self.timer.stop()
        self._scan = None
        self.names.clear()
        self.molecules.clear()

    cls.active = _active_prop
    cls.start = _start
    cls.stop = _stop


if isinstance(_prior_cls, type) and _prior_cls is not _canonical.CompareScene:
    _rebind_legacy_class(_prior_cls, __name__, _canonical)
del _prior_active, _prior_cls, _rebind_legacy_class

sys.modules[__name__] = _canonical
