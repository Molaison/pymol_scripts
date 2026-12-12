"""Live non-destructive in-place display of Studio conditions in PyMOL."""

from __future__ import annotations

import hashlib
from math import isfinite, pi, sin
import struct
from typing import Any, Iterable, Optional, Sequence
from uuid import uuid4

from pymol import cmd
from pymol.cgo import COLOR, CYLINDER, SPHERE

from pymolplugins.core.pymol_display import display_updates

from .bridge import (
    _detect_explicit_atom_float_setting,
    _group_object,
    _restore_atom_setting_map,
)
from .layers import Layer, layers_for_view


# Draw exact atom targets over broad membership when both affect one atom.
_ATOM_PRIORITY = {"coordinate": 1, "restraints": 1, "hotspot": 2}
_SECONDARY_STRUCTURE = {"secondary_structure", "na_ss_state"}
_OVERVIEW_LAYERS = _SECONDARY_STRUCTURE | {"hotspot", "segment", "restraints"}
_SPHERE_SCALES = {"coordinate_group": 0.18, "coordinate": 0.24, "hotspot": 0.40}
_OVERLAY_GROUP = "rfd4_overlays"
_PREVIEW_SETTINGS = ("sphere_scale", "stick_radius", "cartoon_color", "sphere_color")


def _preview_setting_index_map() -> dict[int, str]:
    """Map PyMOL setting indices to preview setting names via ``pymol.setting``."""
    idx_to_name: dict[int, str] = {}
    try:
        from pymol import setting as pymol_setting

        index_dict = getattr(pymol_setting, "index_dict", None) or {}
        name_dict = getattr(pymol_setting, "name_dict", None) or {}
        for sname in _PREVIEW_SETTINGS:
            sidx = index_dict.get(sname)
            if sidx is None and isinstance(name_dict.get(sname), int):
                sidx = name_dict[sname]
            if sidx is not None:
                idx_to_name[int(sidx)] = sname
        if len(idx_to_name) < len(_PREVIEW_SETTINGS):
            for key, val in name_dict.items():
                if isinstance(key, int) and val in _PREVIEW_SETTINGS:
                    idx_to_name[key] = val
    except Exception:
        pass
    return idx_to_name


def _live_coord_checksum(source: str) -> Optional[tuple[Any, ...]]:
    """Compute a fast all-atom coordinate checksum covering 100% of atoms on ``source``."""
    scope = f"model {source}"
    get_coords = getattr(cmd, "get_coords", None)
    if callable(get_coords):
        coords = None
        try:
            coords = get_coords(scope, 1)
        except TypeError:
            try:
                coords = get_coords(scope)
            except Exception:
                coords = None
        except Exception:
            coords = None
        if coords is not None:
            n = len(coords)
            if n == 0:
                return (0, "")
            try:
                import numpy as np

                arr = np.asarray(coords, dtype=np.float64)
                if arr.ndim == 2 and arr.shape[1] == 3 and np.all(np.isfinite(arr)):
                    quantized = np.round(arr * 1000.0).astype("<i8")
                    digest = hashlib.blake2b(quantized.tobytes(), digest_size=16).hexdigest()
                    return (n, digest)
            except Exception:
                pass
            try:
                hasher = hashlib.blake2b(digest_size=16)
                for pt in coords:
                    x, y, z = float(pt[0]), float(pt[1]), float(pt[2])
                    if not (isfinite(x) and isfinite(y) and isfinite(z)):
                        return None
                    hasher.update(
                        struct.pack(
                            "<qqq",
                            round(x * 1000.0),
                            round(y * 1000.0),
                            round(z * 1000.0),
                        )
                    )
                return (n, hasher.hexdigest())
            except Exception:
                pass

    iterate_state = getattr(cmd, "iterate_state", None)
    if callable(iterate_state):
        all_pts: list[tuple[float, float, float]] = []
        try:
            iterate_state(
                1,
                scope,
                "_pts.append((float(x), float(y), float(z)))",
                space={"_pts": all_pts},
            )
            n = len(all_pts)
            if n == 0:
                return (0, "")
            hasher = hashlib.blake2b(digest_size=16)
            for x, y, z in all_pts:
                if not (isfinite(x) and isfinite(y) and isfinite(z)):
                    return None
                hasher.update(
                    struct.pack(
                        "<qqq",
                        round(x * 1000.0),
                        round(y * 1000.0),
                        round(z * 1000.0),
                    )
                )
            return (n, hasher.hexdigest())
        except Exception:
            pass
    return None


def _layer_id(layer: Layer) -> str:
    if layer.layer_id:
        return layer.layer_id
    return f"{layer.key}:{layer.chain or layer.value or layer.label}"


def _rgb_to_pymol_color(rgb: Sequence[float]) -> str:
    return "0x" + "".join(f"{max(0, min(255, round(channel * 255))):02x}" for channel in rgb)


def _draft_highlight_color(rgb: Sequence[float]) -> tuple[float, float, float]:
    # Subtle warm brightening so staged draft layers stand out from committed ones.
    r, g, b = (float(rgb[0]), float(rgb[1]), float(rgb[2]))
    return (
        min(1.0, r * 0.72 + 0.28),
        min(1.0, g * 0.76 + 0.22),
        min(1.0, b * 0.72 + 0.14),
    )


def find_layer_overlaps(
    all_layers: Iterable[Layer],
    atom_indices: Iterable[int],
) -> list[tuple[Layer, int]]:
    """Return ``(layer, overlap_count)`` pairs covering any of ``atom_indices``.

    Args:
        all_layers: Iterable of condition layers to search.
        atom_indices: 0-based atom indices from the current selection.

    Returns:
        List of ``(Layer, overlap_count)`` sorted by descending overlap count.
    """
    target = set(atom_indices)
    if not target:
        return []
    matches: list[tuple[int, Layer]] = []
    for layer in all_layers:
        if not layer.indices:
            continue
        overlap = len(target.intersection(layer.indices))
        if overlap:
            matches.append((overlap, layer))
    matches.sort(key=lambda pair: (-pair[0], pair[1].key, pair[1].label, _layer_id(pair[1])))
    return [(layer, overlap) for overlap, layer in matches]


def find_layers_for_indices(
    all_layers: Iterable[Layer],
    atom_indices: Iterable[int],
    *,
    with_counts: bool = False,
) -> list[Any]:
    """Return layers covering any of ``atom_indices``, ordered by overlap count.

    Args:
        all_layers: Iterable of condition layers to inspect.
        atom_indices: 0-based atom indices from the live selection.
        with_counts: When True, returns ``[(Layer, overlap_count), ...]``;
            when False (default), returns ``[Layer, ...]``.

    Returns:
        Matched ``Layer`` list (or ``(Layer, overlap_count)`` pairs if ``with_counts=True``).
    """
    overlaps = find_layer_overlaps(all_layers, atom_indices)
    if with_counts:
        return overlaps
    return [layer for layer, _ in overlaps]


def _anchor(atoms: dict[int, Any], indices: Sequence[int]) -> tuple[float, ...]:
    candidates = [atoms[i] for i in indices if i in atoms]
    if not candidates:
        return ()
    return tuple(next((atom for atom in candidates if atom.name == "CA"), candidates[0]).coord)


def _segment_points(
    atoms: dict[int, Any],
    segment: tuple[Any, ...],
    origin: tuple[float, float, float],
) -> list[tuple[float, float, float]]:
    before, after, count = segment
    left, right = _anchor(atoms, before), _anchor(atoms, after)
    if not left and not right:
        left, right = origin, (origin[0] + 3.0 + count, origin[1], origin[2])
    elif not left:
        left = (right[0] - 3.0 - count, right[1], right[2])
    elif not right:
        right = (left[0] + 3.0 + count, left[1], left[2])
    coordinates = []
    for step in range(1, count + 1):
        fraction = step / (count + 1)
        base = [a + (b - a) * fraction for a, b in zip(left, right)]
        base[1] += min(8.0, 2.0 + 0.75 * count) * sin(pi * fraction)
        coordinates.append((base[0], base[1], base[2]))
    return coordinates


def _line(start: Sequence[float], end: Sequence[float], color: Sequence[float], radius: float) -> list[Any]:
    return [CYLINDER, *start, *end, radius, *color, *color]


def _layer_draw_key(layer: Layer) -> tuple[Any, ...]:
    return (
        _layer_id(layer),
        layer.key,
        layer.indices,
        layer.color,
        layer.position,
        layer.pair,
        layer.segment,
        layer.atom_level,
        layer.draft,
    )


class ConditionPreview:
    """Live non-destructive in-place condition overlay on the working PyMOL object."""

    find_layers_for_indices = staticmethod(find_layers_for_indices)
    find_layer_overlaps = staticmethod(find_layer_overlaps)

    def __init__(self, bridge: Any) -> None:
        self.bridge = bridge
        self.copy = ""
        self.source = ""
        self.marker = ""
        self.was_enabled = False
        self.sid: Optional[str] = None
        self.last_draw: Any = None
        self.atoms: dict[int, Any] = {}
        self._atom_ids_key: Optional[tuple[int, ...]] = None
        self._coords_checksum: Any = None
        self._placeholders: tuple[int, ...] = ()
        self.origin: tuple[float, float, float] = (0.0, 0.0, 0.0)
        self.enabled: bool = True
        self.hidden_ids: set[str] = set()
        self.draft_layers: tuple[Layer, ...] = ()
        self._draft_sid: Optional[str] = None
        self._draft_rev: Any = None
        self._baselines: dict[str, dict[str, Any]] = {}
        register_fn = getattr(bridge, "register_preview", None)
        if callable(register_fn):
            try:
                register_fn(self)
            except Exception:
                pass

    def baseline_entry_for_atom(
        self,
        source: str,
        atom_id: int,
    ) -> Optional[tuple[int, int, Optional[float]]]:
        """Return captured true Layer-0 baseline ``(color, reps, explicit_sphere_scale)`` for ``atom_id``."""
        baseline = self._baselines.get(source)
        if not baseline:
            return None
        state = (baseline.get("atom_state") or {}).get(int(atom_id))
        if state is None:
            return None
        explicit_ss = (baseline.get("atom_sphere_scale") or {}).get(int(atom_id))
        return (int(state[0]), int(state[1]), explicit_ss)

    def invalidate_draw_cache(self, source: Optional[str] = None) -> None:
        """Invalidate cached draw signature so the next ``draw()`` reflects placeholder updates."""
        if source is None or self.source == source:
            self.last_draw = None

    def _reapply_placeholders(
        self,
        source: str,
        extra_placeholders: Iterable[int] = (),
    ) -> None:
        """Keep placeholder spheres intact on top of baseline or condition overlay styling."""
        if not source:
            return
        reapply = getattr(self.bridge, "reapply_placeholders", None)
        if not callable(reapply):
            return
        get_ids = getattr(self.bridge, "placeholder_atom_ids", None)
        bridge_ids = set(get_ids(source)) if callable(get_ids) else set()
        merged = bridge_ids | {int(x) for x in extra_placeholders}
        if merged:
            reapply(source, sorted(merged))

    def _capture_baseline(self, source: str) -> None:
        """Capture exact pre-overlay per-atom colors, representations, and settings."""
        if not source or source in self._baselines:
            return
        if source not in cmd.get_names("objects"):
            return
        scope = f"model {source}"
        atom_state: dict[int, tuple[int, int]] = {}
        atom_cartoon_color: dict[int, Any] = {}
        atom_sphere_color: dict[int, Any] = {}

        explicit_obj_settings: dict[str, Any] = {}
        has_obj_settings_api = False
        get_obj_settings = getattr(cmd, "get_object_settings", None)
        idx_to_name = _preview_setting_index_map()
        if callable(get_obj_settings) and idx_to_name:
            try:
                raw_settings = get_obj_settings(source)
                has_obj_settings_api = True
                if raw_settings:
                    for item in raw_settings:
                        if isinstance(item, (list, tuple)) and len(item) >= 3:
                            sname = idx_to_name.get(int(item[0]))
                            if sname is not None:
                                explicit_obj_settings[sname] = item[2]
            except Exception:
                has_obj_settings_api = False

        if not has_obj_settings_api:
            for setting_name in ("sphere_scale", "stick_radius"):
                try:
                    obj_val = float(cmd.get_setting_float(setting_name, source))
                    global_val = float(cmd.get_setting_float(setting_name))
                    if abs(obj_val - global_val) > 1e-6:
                        explicit_obj_settings[setting_name] = obj_val
                except Exception:
                    pass
            for setting_name in ("cartoon_color", "sphere_color"):
                try:
                    obj_txt = str(cmd.get_setting_text(setting_name, source))
                    global_txt = str(cmd.get_setting_text(setting_name))
                    if obj_txt != global_txt:
                        explicit_obj_settings[setting_name] = obj_txt
                except Exception:
                    pass

        iterate_fn = getattr(cmd, "iterate", None)
        if callable(iterate_fn):
            try:
                space = {
                    "_state": atom_state,
                    "_cc": atom_cartoon_color,
                    "_sc": atom_sphere_color,
                }
                iterate_fn(
                    scope,
                    "_state[int(ID)] = (int(color), int(reps)); "
                    "_c = s.cartoon_color; "
                    "_cc.__setitem__(int(ID), _c) if _c is not None else None; "
                    "_p = s.sphere_color; "
                    "_sc.__setitem__(int(ID), _p) if _p is not None else None",
                    space=space,
                )
            except Exception:
                atom_state.clear()
                try:
                    iterate_fn(
                        scope,
                        "_state[int(ID)] = (int(color), int(reps))",
                        space={"_state": atom_state},
                    )
                except Exception:
                    pass

        atom_sphere_scale = _detect_explicit_atom_float_setting(source, "sphere_scale")
        atom_stick_radius = _detect_explicit_atom_float_setting(source, "stick_radius")
        bond_stick_radius: list[tuple[int, int, float]] = []
        get_bond = getattr(cmd, "get_bond", None)
        if callable(get_bond):
            try:
                raw_bonds = get_bond("stick_radius", scope, scope) or ()
                for obj_entry in raw_bonds:
                    if not isinstance(obj_entry, (list, tuple)) or len(obj_entry) < 2:
                        continue
                    for b_entry in obj_entry[1] or ():
                        if (
                            isinstance(b_entry, (list, tuple))
                            and len(b_entry) >= 3
                            and b_entry[2] is not None
                        ):
                            bond_stick_radius.append((int(b_entry[0]), int(b_entry[1]), float(b_entry[2])))
            except Exception:
                bond_stick_radius = []

        # Substitute true pre-placeholder Layer-0 baselines for any currently-styled
        # placeholder atoms so placeholder visuals are never captured as user baseline.
        ph_baseline_fn = getattr(self.bridge, "placeholder_baseline_for", None)
        if callable(ph_baseline_fn):
            ph_baselines = ph_baseline_fn(source) or {}
            for aid, entry in ph_baselines.items():
                aid_int = int(aid)
                atom_state[aid_int] = (int(entry[0]), int(entry[1]))
                if entry[2] is not None:
                    atom_sphere_scale[aid_int] = float(entry[2])
                else:
                    atom_sphere_scale.pop(aid_int, None)

        self._baselines[source] = {
            "atom_state": atom_state,
            "explicit_obj_settings": explicit_obj_settings,
            "atom_sphere_scale": atom_sphere_scale,
            "atom_stick_radius": atom_stick_radius,
            "bond_stick_radius": bond_stick_radius,
            "atom_cartoon_color": atom_cartoon_color,
            "atom_sphere_color": atom_sphere_color,
        }

    def _restore_baseline(
        self,
        source: str,
        *,
        reapply_placeholders: bool = True,
    ) -> None:
        """Restore exact original per-atom colors, representations, and settings."""
        baseline = self._baselines.get(source)
        if not baseline or not source:
            return
        if source not in cmd.get_names("objects"):
            return
        scope = f"model {source}"
        explicit_obj_settings = baseline.get("explicit_obj_settings") or {}
        unset_fn = getattr(cmd, "unset", None)
        for setting_name in _PREVIEW_SETTINGS:
            if callable(unset_fn):
                try:
                    unset_fn(setting_name, scope)
                except Exception:
                    pass
            if setting_name in explicit_obj_settings:
                try:
                    cmd.set(setting_name, explicit_obj_settings[setting_name], source)
                except Exception:
                    pass
            elif callable(unset_fn):
                try:
                    unset_fn(setting_name, source)
                except Exception:
                    pass

        atom_state = baseline.get("atom_state") or {}
        alter_fn = getattr(cmd, "alter", None)
        if atom_state and callable(alter_fn):
            try:
                alter_fn(
                    scope,
                    "color, reps = _state.get(int(ID), (color, reps))",
                    space={"_state": atom_state},
                )
            except Exception:
                pass
        _restore_atom_setting_map(source, "sphere_scale", baseline.get("atom_sphere_scale") or {})
        _restore_atom_setting_map(source, "stick_radius", baseline.get("atom_stick_radius") or {})
        bond_sr = baseline.get("bond_stick_radius") or ()
        set_bond = getattr(cmd, "set_bond", None)
        if bond_sr and callable(set_bond):
            for idx1, idx2, rad in bond_sr:
                try:
                    set_bond(
                        "stick_radius",
                        rad,
                        f"({scope}) and index {idx1}",
                        f"({scope}) and index {idx2}",
                    )
                except Exception:
                    pass
        _restore_atom_setting_map(source, "cartoon_color", baseline.get("atom_cartoon_color") or {})
        _restore_atom_setting_map(source, "sphere_color", baseline.get("atom_sphere_color") or {})
        for refresh_name in ("recolor", "rebuild"):
            fn = getattr(cmd, refresh_name, None)
            if callable(fn):
                try:
                    fn(scope)
                except Exception:
                    pass
        if reapply_placeholders:
            self._reapply_placeholders(source)

    def set_layer_hidden(self, layer_id: str, hidden: bool) -> None:
        """Toggle visibility for a single condition layer by its stable ``layer_id``."""
        if hidden:
            self.hidden_ids.add(layer_id)
        else:
            self.hidden_ids.discard(layer_id)

    def is_layer_hidden(self, layer_id: str) -> bool:
        """Return True if ``layer_id`` is currently hidden from the 3D overlay."""
        return layer_id in self.hidden_ids

    def set_draft_layers(
        self,
        layers: Iterable[Layer],
        sid: Optional[str] = None,
        revision: Any = None,
    ) -> None:
        """Stage optimistic/draft condition layers bound to ``(sid, revision)``."""
        self.draft_layers = tuple(layers)
        if self.draft_layers:
            self._draft_sid = sid
            self._draft_rev = revision
        else:
            self._draft_sid = None
            self._draft_rev = None

    def _active_draft_layers(self, sid: str, view: dict[str, Any]) -> tuple[Layer, ...]:
        if not self.draft_layers:
            return ()
        if self._draft_sid is None and self._draft_rev is None:
            return self.draft_layers
        if (self._draft_sid, self._draft_rev) == (sid, view.get("revision")):
            return self.draft_layers
        return ()

    def clear(self, restore_default_style: bool = True) -> None:
        """Remove CGO markers and restore exact pre-overlay baseline styling on the live object.

        Never deletes ``self.source`` and never alters the user's active PyMOL selection.

        Args:
            restore_default_style: When True, restores the captured pre-overlay
                per-atom colors, representations, and object settings.
        """
        if not self.marker and not self.source and self.last_draw is None and not self._baselines:
            self.bridge.preview_object = None
            return

        names = set(cmd.get_names("objects"))
        with display_updates(cmd):
            self.bridge.preview_object = None
            if self.marker and self.marker in names:
                cmd.delete(self.marker)
            if restore_default_style:
                sources_to_restore = list(dict.fromkeys(([self.source] if self.source else []) + list(self._baselines.keys())))
                for src in sources_to_restore:
                    if src and src in names and src in self._baselines:
                        self._restore_baseline(src)
                    self._baselines.pop(src, None)
            elif self.source:
                self._baselines.pop(self.source, None)

        if self._draft_sid is None and self._draft_rev is None:
            self.draft_layers = ()
        self.source = ""
        self.copy = ""
        self.marker = ""
        self.sid = None
        self.last_draw = None
        self.atoms = {}
        self._atom_ids_key = None
        self._coords_checksum = None
        self._placeholders = ()

    def _refresh_atoms(self, sid: str, view: dict[str, Any], force: bool = False) -> None:
        source = self.bridge.assert_current(sid, allow_rigid_move=True)
        atom_ids = tuple(int(aid) for aid in view["atom_ids"])
        coord_sig = _live_coord_checksum(source)
        self.bridge.preview_object = None
        self.copy = ""

        if (
            not force
            and self.sid == sid
            and self.source == source
            and self._atom_ids_key == atom_ids
            and self._coords_checksum == coord_sig
            and self.atoms
        ):
            return

        prev_source = self.source
        if prev_source and prev_source != source and prev_source in self._baselines:
            if prev_source in cmd.get_names("objects"):
                self._restore_baseline(prev_source)
            self._baselines.pop(prev_source, None)

        atoms = {int(atom.id): atom for atom in cmd.get_model(f"%{source}", state=1).atom}
        if len(atoms) != len(atom_ids) or set(atoms) != set(atom_ids):
            raise ValueError("当前 PyMOL 对象的原子与条件视图不匹配，请恢复服务端显示。")

        self.source = source
        self.sid = sid
        self._atom_ids_key = atom_ids
        self._coords_checksum = coord_sig
        self.atoms = {i: atoms[atom_id] for i, atom_id in enumerate(atom_ids)}
        placeholders = set(view.get("placeholder_ids", ()))
        self._placeholders = tuple(placeholders)
        base = [atom.coord for atom in self.atoms.values() if int(atom.id) not in placeholders]
        if base:
            self.origin = (
                max(coord[0] for coord in base) + 4.0,
                sum(coord[1] for coord in base) / len(base),
                sum(coord[2] for coord in base) / len(base),
            )
        else:
            self.origin = (0.0, 0.0, 0.0)

    def draw(
        self,
        sid: str,
        view: dict[str, Any],
        selected: Optional[Sequence[Layer]],
        all_layers: Sequence[Layer],
        force: bool = False,
    ) -> None:
        """Render committed and draft condition overlays directly onto the live object.

        Args:
            sid: Active session ID.
            view: Current server view dictionary.
            selected: Focused subset of layers, or ``None`` for the overview mode.
            all_layers: Full tuple/list of layers for ``view``.
            force: When True, bypasses the draw signature cache and forces a redraw.
        """
        if not self.enabled:
            if self.marker or self.source or self.last_draw is not None or self._baselines:
                self.clear(restore_default_style=True)
            return

        if self.sid is not None and self.sid != sid:
            if self._draft_sid is None and self._draft_rev is None:
                self.draft_layers = ()
            if self.source:
                self.clear(restore_default_style=True)

        self._refresh_atoms(sid, view, force=force)

        bound_drafts = self._active_draft_layers(sid, view)
        selected_sig = None if selected is None else tuple(_layer_draw_key(layer) for layer in selected)
        all_sig = tuple(_layer_draw_key(layer) for layer in all_layers)
        draft_sig = tuple(_layer_draw_key(layer) for layer in bound_drafts)
        placeholders = {int(x) for x in view.get("placeholder_ids", ())}
        placeholder_sig = tuple(sorted(placeholders))
        signature = (
            sid,
            self.source,
            view.get("revision"),
            self._coords_checksum,
            placeholder_sig,
            selected_sig,
            all_sig,
            frozenset(self.hidden_ids),
            draft_sig,
        )
        if not force and self.last_draw == signature:
            return

        scope = f"%{self.source}"
        # Broad conditioning is inspection detail. The overview keeps the
        # backbone neutral so explicit targets and insertions stay visible.
        base_active = (
            tuple(layer for layer in all_layers if layer.key in _OVERVIEW_LAYERS or layer.position)
            if selected is None
            else tuple(selected)
        )
        active = tuple(layer for layer in base_active if _layer_id(layer) not in self.hidden_ids)
        draft_active = tuple(
            layer for layer in bound_drafts if _layer_id(layer) not in self.hidden_ids
        )
        secondary = tuple(
            layer
            for layer in (*all_layers, *bound_drafts)
            if layer.key in _SECONDARY_STRUCTURE and _layer_id(layer) not in self.hidden_ids
        )
        segments = [
            layer
            for layer in (*all_layers, *bound_drafts)
            if layer.segment and _layer_id(layer) not in self.hidden_ids
        ]
        has_overlay = bool(active or draft_active or segments)
        select = cmd.get_unused_name("rfd4_overlay_atoms")
        geometry: list[Any] = []

        with display_updates(cmd):
            if self.marker:
                if self.marker in cmd.get_names("objects"):
                    cmd.delete(self.marker)
                self.marker = ""

            if self.source not in self._baselines:
                self._capture_baseline(self.source)
            else:
                self._restore_baseline(self.source, reapply_placeholders=not has_overlay)

            if has_overlay:
                try:
                    cmd.hide("everything", scope)
                    cmd.show("cartoon", scope)
                    cmd.show("sticks", f"({scope}) and not polymer")
                    cmd.color("gray70", scope)
                    cmd.set("cartoon_color", "gray70", scope)
                    for layer in sorted(active, key=lambda item: _ATOM_PRIORITY.get(item.key, 0)):
                        self._draw_layer(layer, select, placeholders, geometry, is_draft=layer.draft)
                    for layer in sorted(draft_active, key=lambda item: _ATOM_PRIORITY.get(item.key, 0)):
                        self._draw_layer(layer, select, placeholders, geometry, is_draft=True)
                    for index, layer in enumerate(segments):
                        base_color = next(
                            (
                                state.color
                                for state in secondary
                                if set(state.indices).intersection(layer.indices)
                            ),
                            layer.color,
                        )
                        seg_color = _draft_highlight_color(base_color) if layer.draft else base_color
                        self._draw_segment(layer, seg_color, index, geometry)
                    # Keep placeholder spheres visible on top of active condition overlays.
                    self._reapply_placeholders(self.source, placeholders)
                    if geometry:
                        self.marker = f"rfd4_markers_{uuid4().hex[:8]}"
                        cmd.load_cgo(geometry, self.marker, zoom=0)
                        _group_object(_OVERLAY_GROUP, self.marker)
                except Exception:
                    if self.marker and self.marker in cmd.get_names("objects"):
                        cmd.delete(self.marker)
                    self.marker = ""
                    self._restore_baseline(self.source, reapply_placeholders=True)
                    self.last_draw = None
                    raise
                finally:
                    try:
                        cmd.delete(select)
                    except Exception:
                        pass

        self.last_draw = signature

    def _draw_layer(
        self,
        layer: Layer,
        selection: str,
        placeholders: set[int],
        geometry: list[Any],
        *,
        is_draft: bool = False,
    ) -> None:
        rgb = _draft_highlight_color(layer.color) if is_draft else layer.color
        if layer.position:
            radius = 0.78 if is_draft else 0.70
            geometry.extend([COLOR, *rgb, SPHERE, *layer.position, radius])
            if layer.pair and layer.pair[0]:
                geometry.extend(_line(*layer.pair, rgb, 0.14 if is_draft else 0.12))

        ids = [
            int(self.atoms[i].id)
            for i in layer.indices
            if i in self.atoms and int(self.atoms[i].id) not in placeholders
        ]
        if not ids:
            return

        cmd.select_list(selection, self.source, ids, mode="id", quiet=1)
        color = _rgb_to_pymol_color(rgb)
        if layer.key in _SECONDARY_STRUCTURE:
            cmd.set("cartoon_color", color, selection)
            cmd.show("cartoon", selection)
            return

        cmd.show("sticks", selection)
        cmd.set("stick_radius", 0.26 if is_draft else 0.22, selection)
        cmd.color(color, selection)
        if is_draft or layer.atom_level or layer.key in ("coordinate", "hotspot", "restraints"):
            cmd.show("spheres", selection)
            cmd.set("sphere_color", color, selection)
            scale = _SPHERE_SCALES.get(layer.key, 0.30) + (0.08 if is_draft else 0.0)
            cmd.set("sphere_scale", scale, selection)
        if layer.key == "restraints" and len(ids) == 2:
            id_set = set(ids)
            coords = [self.atoms[i].coord for i in layer.indices if i in self.atoms and int(self.atoms[i].id) in id_set]
            if len(coords) == 2:
                geometry.extend(_line(coords[0], coords[1], rgb, 0.14 if is_draft else 0.12))

    def _draw_segment(
        self,
        layer: Layer,
        color: Sequence[float],
        index: int,
        geometry: list[Any],
    ) -> None:
        left, right, _ = layer.segment
        x, y, z = self.origin
        points = _segment_points(self.atoms, layer.segment, (x, y + 5.0 * index, z))
        for point in points:
            geometry.extend([COLOR, *color, SPHERE, *point, 0.39])
        for start, end in zip([_anchor(self.atoms, left), *points], [*points, _anchor(self.atoms, right)]):
            if start and end:
                geometry.extend(_line(start, end, color, 0.10))
