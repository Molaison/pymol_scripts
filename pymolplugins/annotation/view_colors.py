"""Dataset color settings and reversible overrides for Review structure roles."""

import re


_COLOR_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
_HEX_COLOR = re.compile(r"(?:#|0x)([0-9a-f]{6})", re.I)
_REP_COLORS = ("cartoon_color", "ribbon_color", "stick_color", "surface_color",
               "line_color", "sphere_color", "mesh_color", "dot_color")


def normalize_view_color(value):
    """Return an empty automatic color, a PyMOL color name or a PyMOL RGB token."""
    if not isinstance(value, str):
        raise ValueError("Use a PyMOL color name or #RRGGBB")
    value = value.strip()
    if not value:
        return ""
    rgb = _HEX_COLOR.fullmatch(value)
    if rgb:
        return "0x" + rgb[1].lower()
    if len(value) > 128 or not _COLOR_NAME.fullmatch(value):
        raise ValueError("Use a PyMOL color name or #RRGGBB")
    return value


def validate_view_colors(raw):
    if not isinstance(raw, dict) or set(raw) - {"model", "fixed"}:
        raise ValueError("view_colors accepts model and fixed reference colors")
    fixed = raw.get("fixed", {})
    if not isinstance(fixed, dict) or any(not isinstance(key, str) or not key for key in fixed):
        raise ValueError("view_colors.fixed must map reference step names to colors")
    result = {}
    model = normalize_view_color(raw.get("model", ""))
    if model:
        result["model"] = model
    colors = {name: normalize_view_color(value) for name, value in fixed.items()}
    colors = {name: value for name, value in colors.items() if value}
    if colors:
        result["fixed"] = colors
    return result


def _local_settings(api, name):
    return {index: value for index, _, value in (api.get_object_settings(name) or ())}


def _tracked_settings(record):
    # A running Review may still hold a layer created before incremental updates.
    if len(record) == 2:
        return record
    identity, applied, entries = record
    return identity, {key: (number, original, applied) for key, (number, original) in entries.items()}


def _restore_settings(api, name, entries, current):
    for key, (number, original, applied) in entries.items():
        if current.get(number) != applied:
            continue
        if original is None:
            api.unset(key, name, quiet=1)
        else:
            api.set(key, original, name, quiet=1)


class StructureColorLayer:
    """Keep user colors on the rendered roles, writing only changed settings."""

    def __init__(self):
        self.objects = {}

    def apply(self, api, targets, *, element_sticks=()):
        from pymol import setting
        from .reference_track import molecule_identity

        resolved = {name: api.get_color_index(color) for name, color in targets.items()}
        invalid = tuple(sorted({targets[name] for name, index in resolved.items() if index < 0}))
        desired = {name: dict.fromkeys(_REP_COLORS, index)
                   for name, index in resolved.items() if index >= 0}
        for name in element_sticks:
            desired.setdefault(name, {})["stick_color"] = -1
        indices = {key: setting._get_index(key) for key in _REP_COLORS}
        self.restore(api, set(self.objects) - desired.keys())
        try:
            for name, values in desired.items():
                identity = molecule_identity(api, name)
                current = _local_settings(api, name)
                previous_id, previous = _tracked_settings(self.objects.get(name, (None, {})))
                if identity != previous_id:
                    previous = {}
                _restore_settings(api, name, {k: v for k, v in previous.items() if k not in values}, current)
                saved = {}
                self.objects[name] = identity, saved
                for key, value in values.items():
                    number = indices[key]
                    observed = current.get(number)
                    owned = key in previous and observed == previous[key][2]
                    if observed == value and not owned:
                        continue
                    original = previous[key][1] if owned else observed
                    saved[key] = number, original, value
                    if observed != value:
                        api.set(key, value, name, quiet=1)
        except Exception:
            self.restore(api)
            raise
        return invalid

    def restore(self, api, names=None):
        from .reference_track import molecule_identity

        selected = set(self.objects) if names is None else self.objects.keys() & names
        if not selected:
            return
        existing = set(api.get_names("objects"))
        for name in selected:
            identity, previous = _tracked_settings(self.objects.pop(name))
            if name not in existing or molecule_identity(api, name, create=False) != identity:
                continue
            _restore_settings(api, name, previous, _local_settings(api, name))
