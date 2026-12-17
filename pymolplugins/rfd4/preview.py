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

from .bridge import _group_object, _restore_atom_setting_map, _setting_index_for_name
from .layers import Layer, layers_for_view


# Draw exact atom targets over broad membership when both affect one atom.
_ATOM_PRIORITY = {"coordinate": 1, "restraints": 1, "hotspot": 2}
_SECONDARY_STRUCTURE = {"secondary_structure", "na_ss_state"}
_OVERVIEW_LAYERS = _SECONDARY_STRUCTURE | {"hotspot", "segment", "restraints"}
_SPHERE_SCALES = {"coordinate_group": 0.18, "coordinate": 0.24, "hotspot": 0.40}
_OVERLAY_GROUP = "rfd4_overlays"


class _PreviewAppearance:
    """Shared view plus the explicit sphere and bond settings used by RFD4."""

    def __init__(self, source):
        from pymolplugins.presentation.reference_style import AppearanceSnapshot

        self.view = AppearanceSnapshot(cmd, source)
        self.indices = {}
        self.atom_settings = {"sphere_color": {}, "sphere_scale": {}}
        setting_names = {_setting_index_for_name(name): name for name in self.atom_settings}

        def remember(atom_id, index, settings):
            self.indices[atom_id] = index
            for key in settings:
                if key in setting_names:
                    self.atom_settings[setting_names[key]][atom_id] = settings[key]

        scope = f"%{source}"
        cmd.iterate(scope, "remember(ID, index, s)", space={"remember": remember})
        self.bonds = {
            (first, second): radius
            for _, bonds in cmd.get_bond("stick_radius", scope, scope)
            for first, second, radius in bonds if radius is not None
        }

    def restore(self, rendered):
        source = self.view.name
        live = _PreviewAppearance(source)
        if live.view.identity != self.view.identity:
            return
        if not self.view.restore_view(cmd):
            return
        for name, original in self.atom_settings.items():
            previous = rendered.atom_settings[name] if rendered else live.atom_settings[name]
            wanted = self._merge(original, previous, live.atom_settings[name])
            if wanted != live.atom_settings[name]:
                cmd.unset(name, f"model {source}")
                _restore_atom_setting_map(source, name, wanted)
        previous = rendered.bonds if rendered else live.bonds
        bonds = self._merge(self.bonds, previous, live.bonds)
        if bonds != live.bonds:
            scope = f"%{source}"
            cmd.unset_bond("stick_radius", scope, scope)
            for (first, second), radius in bonds.items():
                cmd.set_bond("stick_radius", radius, f"{scope} and index {first}", f"{scope} and index {second}")

    @staticmethod
    def _merge(original, rendered, live):
        """Keep later edits including explicit removal of a setting."""
        result = original.copy()
        for key in rendered.keys() | live.keys():
            if live.get(key) != rendered.get(key):
                if key in live:
                    result[key] = live[key]
                else:
                    result.pop(key, None)
        return result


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
        self._baselines: dict[str, _PreviewAppearance] = {}
        self._rendered: Optional[_PreviewAppearance] = None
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
        index = baseline.indices.get(atom_id)
        state = baseline.view.atoms.get(index)
        if state is None:
            return None
        return (*state, baseline.atom_settings["sphere_scale"].get(atom_id))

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
        baseline = _PreviewAppearance(source)
        # Placeholder spheres have their own lifetime outside the condition layer.
        scales = baseline.atom_settings["sphere_scale"]
        for atom_id, (color, reps, scale) in self.bridge.placeholder_baseline_for(source).items():
            index = baseline.indices.get(atom_id)
            if index is not None:
                baseline.view.atoms[index] = (color, reps)
                if scale is None:
                    scales.pop(atom_id, None)
                else:
                    scales[atom_id] = scale
        baseline.view.track_view(cmd)
        self._baselines[source] = baseline

    def _restore_baseline(self, source: str, *, reapply_placeholders: bool = True) -> None:
        baseline = self._baselines.get(source)
        if baseline is None or source not in cmd.get_names("objects"):
            return
        baseline.restore(self._rendered)
        self._baselines.pop(source)
        self._rendered = None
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
        self._rendered = None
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

            if self.source in self._baselines:
                self._restore_baseline(self.source, reapply_placeholders=not has_overlay)

            if has_overlay:
                self._capture_baseline(self.source)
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
                    self._rendered = _PreviewAppearance(self.source)
                    # The interval up to the next view (or live scene) belongs to native
                    # edits. Keep its starting point tracked until this preview is removed.
                    self._rendered.view.track_view(cmd)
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
