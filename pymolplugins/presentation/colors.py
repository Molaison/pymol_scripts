"""Canonical view color validation and reversible per-object color overrides."""

from __future__ import annotations

import re

from pymolplugins.scene import molecule_identity


_COLOR_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
_HEX_COLOR = re.compile(r"(?:#|0x)([0-9a-f]{6})", re.I)
REP_COLOR_SETTINGS = (
    "cartoon_color",
    "ribbon_color",
    "stick_color",
    "surface_color",
    "line_color",
    "sphere_color",
    "mesh_color",
    "dot_color",
)
_REP_COLORS = REP_COLOR_SETTINGS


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
    if not isinstance(fixed, dict) or any(
        not isinstance(key, str) or not key for key in fixed
    ):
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
    # A running session may still hold a layer created before incremental updates.
    if len(record) == 2:
        return record
    identity, applied, entries = record
    return identity, {
        key: (number, original, applied) for key, (number, original) in entries.items()
    }


def _restore_settings(api, name, entries, current, undo_writes=None):
    for key, (number, original, applied) in entries.items():
        observed = current.get(number)
        if observed != applied:
            continue
        if undo_writes is not None:
            undo_writes.append((name, key, observed))
        if original is None:
            api.unset(key, name, quiet=1)
        else:
            api.set(key, original, name, quiet=1)


def _setting_index(api, key):
    if hasattr(api, "setting_index"):
        return api.setting_index(key)
    from pymol import setting

    return setting._get_index(key)


def _rollback_writes(api, undo_writes):
    existing = set(api.get_names("objects") or ())
    for name, key, prior_value in reversed(undo_writes):
        if name not in existing:
            continue
        if prior_value is None:
            api.unset(key, name, quiet=1)
        else:
            api.set(key, prior_value, name, quiet=1)


class StructureColorLayer:
    """Keep user colors on rendered roles transactionally, writing only changed settings."""

    def __init__(self):
        self.objects = {}

    def apply(self, api, targets, *, element_sticks=()):
        resolved = {name: api.get_color_index(color) for name, color in targets.items()}
        invalid = tuple(
            sorted({targets[name] for name, index in resolved.items() if index < 0})
        )
        desired = {
            name: dict.fromkeys(REP_COLOR_SETTINGS, index)
            for name, index in resolved.items()
            if index >= 0
        }
        for name in element_sticks:
            desired.setdefault(name, {})["stick_color"] = -1
        indices = {key: _setting_index(api, key) for key in REP_COLOR_SETTINGS}

        prev_objects = {
            name: (rec_id, dict(entries))
            for name, rec in self.objects.items()
            for rec_id, entries in (_tracked_settings(rec),)
        }
        next_objects = dict(prev_objects)
        undo_writes = []
        existing = set(api.get_names("objects") or ())

        try:
            # First restore objects removed from desired targets.
            for removed_name in set(prev_objects) - desired.keys():
                identity, previous = prev_objects[removed_name]
                next_objects.pop(removed_name, None)
                if (
                    removed_name not in existing
                    or molecule_identity(api, removed_name, create=False) != identity
                ):
                    continue
                _restore_settings(
                    api,
                    removed_name,
                    previous,
                    _local_settings(api, removed_name),
                    undo_writes=undo_writes,
                )

            # Then incrementally apply desired settings per target.
            for name, values in desired.items():
                identity = molecule_identity(api, name)
                if identity is None:
                    next_objects.pop(name, None)
                    continue
                current = _local_settings(api, name)
                previous_id, previous = prev_objects.get(name, (None, {}))
                if identity != previous_id:
                    previous = {}
                _restore_settings(
                    api,
                    name,
                    {k: v for k, v in previous.items() if k not in values},
                    current,
                    undo_writes=undo_writes,
                )
                saved = {}
                for key, value in values.items():
                    number = indices[key]
                    observed = current.get(number)
                    owned = key in previous and observed == previous[key][2]
                    if observed == value and not owned:
                        continue
                    original = previous[key][1] if owned else observed
                    saved[key] = number, original, value
                    if observed != value:
                        undo_writes.append((name, key, observed))
                        api.set(key, value, name, quiet=1)
                next_objects[name] = (identity, saved)
        except Exception:
            _rollback_writes(api, undo_writes)
            self.objects = prev_objects
            raise

        self.objects = next_objects
        return invalid

    def restore(self, api, names=None):
        selected = set(self.objects) if names is None else self.objects.keys() & names
        if not selected:
            return
        existing = set(api.get_names("objects") or ())
        for name in selected:
            identity, previous = _tracked_settings(self.objects[name])
            if (
                name in existing
                and molecule_identity(api, name, create=False) == identity
            ):
                _restore_settings(api, name, previous, _local_settings(api, name))
            self.objects.pop(name, None)
