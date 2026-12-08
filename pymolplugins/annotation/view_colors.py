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


class StructureColorLayer:
    """Apply and restore only object-level representation colors owned by Review."""

    def __init__(self):
        self.objects = {}

    def apply(self, api, targets):
        from pymol import setting
        from .reference_track import molecule_identity

        self.restore(api)
        settings = {key: setting._get_index(key) for key in _REP_COLORS}
        resolved = {name: api.get_color_index(color) for name, color in targets.items()}
        invalid = tuple(sorted({targets[name] for name, index in resolved.items() if index < 0}))
        try:
            for name, index in resolved.items():
                if index < 0:
                    continue
                current = _local_settings(api, name)
                previous = {key: (number, current.get(number)) for key, number in settings.items()}
                self.objects[name] = molecule_identity(api, name), index, previous
                for key in settings:
                    api.set(key, index, name, quiet=1)
        except Exception:
            self.restore(api)
            raise
        return invalid

    def restore(self, api):
        from .reference_track import molecule_identity

        objects, self.objects = self.objects, {}
        if not objects:
            return
        names = set(api.get_names("objects"))
        for name, (identity, applied, previous) in objects.items():
            if name not in names or molecule_identity(api, name, create=False) != identity:
                continue
            current = _local_settings(api, name)
            for key, (number, value) in previous.items():
                if current.get(number) != applied:
                    continue
                if value is None:
                    api.unset(key, name, quiet=1)
                else:
                    api.set(key, value, name, quiet=1)
