"""Unified Stage 0 POSE alignment engine (Layer 1, pure Python + PyMOL API).

Consolidates rigid fitting, anchor extraction, reversible pose sessions, and
comparison-copy alignment previously duplicated across ``annotation/reference_track``,
``annotation/comparison``, ``annotation/pocket_reference_review``,
``annotation/pocket_variants``, ``host/compare_structures``, and ``collections/core``.

Constitutional guarantees (``docs/architecture_core.md``):
- Stage 0 ``POSE`` changes coordinates / object TTT matrices only — never
  colors or representations of managed scene objects.
- When a ``SceneRegistry`` is supplied, transforms are applied strictly through
  ``SceneRegistry``, enforcing ``EXTERNAL``, ``UnregisteredObjectError``, and
  stale-object protection, rigid matrix validation, native-group closure
  pre-validation, CGO TTT composition, and automatic ``DERIVED`` cascade
  without double-moving.
- Camera invariance is enforced by ``CameraGuard`` under ``CameraPolicy.NEVER``.
"""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from math import isfinite
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple
from uuid import uuid4

from pymolplugins.core.math3d import (
    GeometryError,
    RigidFit,
    fit_rigid_transform,
    homogeneous_to_ttt,
    identity4,
    mat4_multiply,
    ttt_to_homogeneous,
    validate_rigid_matrix,
)
from pymolplugins.scene.identity import molecule_identity
from pymolplugins.scene.pipeline import CameraGuard
from pymolplugins.scene.registry import (
    ExternalObjectError,
    SceneRegistry,
    StaleObjectError,
    UnregisteredObjectError,
    _native_group_closure,
)
from pymolplugins.scene.roles import CameraPolicy, SceneRole

from .contracts import (
    AlignmentMethod,
    AlignmentResult,
    AlignmentSpec,
    ComparisonOverlay,
)


def _default_api(api):
    if api is not None:
        return api
    from pymol import cmd

    return cmd


def _safe_object_type(api, name: str) -> str:
    if not hasattr(api, "get_type"):
        return ""
    try:
        return str(api.get_type(name) or "")
    except Exception:
        return ""


def _invert_rigid_matrix(m: Sequence[float]) -> Tuple[float, ...]:
    """Return the exact inverse of a row-major proper rigid 4x4 matrix."""
    r00, r01, r02, tx = m[0], m[1], m[2], m[3]
    r10, r11, r12, ty = m[4], m[5], m[6], m[7]
    r20, r21, r22, tz = m[8], m[9], m[10], m[11]
    itx = -(r00 * tx + r10 * ty + r20 * tz)
    ity = -(r01 * tx + r11 * ty + r21 * tz)
    itz = -(r02 * tx + r12 * ty + r22 * tz)
    return (
        r00, r10, r20, itx,
        r01, r11, r21, ity,
        r02, r12, r22, itz,
        0.0, 0.0, 0.0, 1.0,
    )


def object_scope(name: str, selection: str = "") -> str:
    """Scope an optional selection expression to PyMOL object ``name``."""
    return f"%{name} and ({selection})" if selection else f"%{name}"


def molecular_scope(api, name: str) -> str:
    """Return a PyMOL selection covering molecular member(s) of ``name`` (or group)."""
    api = _default_api(api)
    if not name or name not in api.get_names("objects"):
        raise ValueError("The structure is no longer loaded.")
    objects = (
        api.get_object_list(f"%{name}")
        if _safe_object_type(api, name) == "object:group"
        else [name]
    )
    molecules = [
        f"%{obj}" for obj in objects if _safe_object_type(api, obj) == "object:molecule"
    ]
    if not molecules:
        raise ValueError("Choose a molecular structure.")
    return "(" + " or ".join(molecules) + ")"


def selection_coordinates(api, selection: str, *, state: int = 1) -> List[Tuple[object, Sequence[float]]]:
    """Return ``[(atom, xyz), ...]`` for ``selection`` in ``state``."""
    atoms = api.get_model(selection, state).atom
    coords = api.get_coords(selection, state)
    return list(zip(atoms, coords)) if coords is not None else []


def ligand_atom_coordinates(selected: Iterable[Tuple[object, Sequence[float]]]) -> Dict[Tuple[str, str], Sequence[float]]:
    """Index unique heavy-atom ``(name, element)`` pairs in one ligand residue."""
    items = list(selected)
    residues = {(atom.segi, atom.chain, atom.resi, atom.resn) for atom, _ in items}
    if len(residues) != 1:
        raise ValueError("Select exactly one ligand residue on each side")
    names = [(atom.name, atom.symbol, xyz) for atom, xyz in items]
    counts = Counter((name, element) for name, element, _ in names)
    return {
        (name, element): xyz
        for name, element, xyz in names
        if counts[name, element] == 1
    }


def ligand_anchor_pairs(
    rows: Iterable[Tuple[object, Sequence[float]]],
    refs: Iterable[Tuple[object, Sequence[float]]],
) -> List[Tuple[Sequence[float], Sequence[float]]]:
    """Return corresponding ligand heavy-atom coordinates in deterministic order."""
    mobile_map = ligand_atom_coordinates(rows)
    target_map = ligand_atom_coordinates(refs)
    shared = sorted(mobile_map.keys() & target_map.keys())
    if len(shared) < 3:
        raise ValueError(
            "Ligand alignment needs at least three shared heavy-atom names and elements"
        )
    return [(mobile_map[key], target_map[key]) for key in shared]


@contextmanager
def preserve_alignment_selections(api):
    """Save and restore PyMOL's implicit ``_align1`` / ``_align2`` selections.

    Never deletes a real PyMOL object that happens to share the name ``_align1``
    or ``_align2``.
    """
    api = _default_api(api)
    selections = set(api.get_names("selections"))
    existing_objects = set(api.get_names("objects"))
    enabled = set(api.get_names("selections", enabled_only=1))
    saved: Dict[str, str] = {}
    try:
        for name in ("_align1", "_align2"):
            if name in selections:
                backup = f"sa_reference_selection_{uuid4().hex}"
                saved[name] = backup
                api.select(backup, f"%{name}", enable=0, quiet=1)
        yield
    finally:
        current_selections = set(api.get_names("selections"))
        current_objects = set(api.get_names("objects"))
        for name in ("_align1", "_align2"):
            if name in saved:
                api.select(
                    name, f"%{saved[name]}", enable=int(name in enabled), quiet=1
                )
                api.delete(saved[name])
            elif (
                name not in selections
                and name not in existing_objects
                and name not in current_objects
                and name in current_selections
            ):
                api.delete(name)


def _model_index_coords(
    api, selection: str, models: Set[str], *, state: int = 1
) -> Dict[Tuple[str, int], Sequence[float]]:
    coords: Dict[Tuple[str, int], Sequence[float]] = {}
    for model in sorted(models):
        scoped = f"({selection}) and %{model}"
        for atom, xyz in selection_coordinates(api, scoped, state=state):
            coords[(model, atom.index)] = xyz
    return coords


def _owner_molecule_names(api, owner: str) -> Set[str]:
    if _safe_object_type(api, owner) == "object:group":
        return set(api.get_object_list(f"%{owner}"))
    return {owner}


def protein_ca_anchor_pairs(
    api,
    mobile_selection: str,
    target_selection: str,
    mobile_owner: str,
    target_owner: str,
    *,
    state: int = 1,
) -> List[Tuple[Sequence[float], Sequence[float]]]:
    """Match Cα atom pairs via non-mutating PyMOL sequence alignment (``transform=0``)."""
    return matched_atom_pairs(
        api, mobile_selection, target_selection, mobile_owner, target_owner,
        method="align", cycles=0, state=state,
    )


def matched_atom_pairs(api, mobile_selection, target_selection, mobile_owner, target_owner,
                       *, method, cycles=5, state=1):
    """Resolve PyMOL correspondences without transforming either source object."""
    if method == "pair_fit":
        rows = api.get_coords(mobile_selection, state)
        refs = api.get_coords(target_selection, state)
        if rows is None or refs is None or len(rows) != len(refs) or len(rows) < 3:
            raise ValueError("Atom order needs equal selection sizes and at least three atoms")
        return list(zip(rows, refs))
    if method not in ("align", "super", "fit"):
        raise ValueError(f"Unknown alignment method {method}")
    alignment = f"sa_reference_alignment_{uuid4().hex}"
    mobile_models = _owner_molecule_names(api, mobile_owner)
    target_models = _owner_molecule_names(api, target_owner)
    try:
        with preserve_alignment_selections(api):
            args = dict(object=alignment, mobile_state=state, target_state=state, quiet=1)
            if method == "fit":
                api.rms(mobile_selection, target_selection, matchmaker=0, cycles=0, **args)
            else:
                getattr(api, method)(mobile_selection, target_selection, cycles=cycles, transform=0, **args)
        mobile_coords = _model_index_coords(api, mobile_selection, mobile_models, state=state)
        target_coords = _model_index_coords(api, target_selection, target_models, state=state)
        pairs: List[Tuple[Sequence[float], Sequence[float]]] = []
        for column in api.get_raw_alignment(alignment, active_only=0):
            mobile_hit = next(
                ((model, index) for model, index in column if model in mobile_models),
                None,
            )
            target_hit = next(
                ((model, index) for model, index in column if model in target_models),
                None,
            )
            if (
                mobile_hit is not None
                and target_hit is not None
                and mobile_hit in mobile_coords
                and target_hit in target_coords
            ):
                pairs.append((mobile_coords[mobile_hit], target_coords[target_hit]))
        if len(pairs) < 3:
            raise ValueError(f"{method} matched {len(pairs)} atoms · At least 3 required")
        return pairs
    finally:
        api.delete(alignment)


def fit_point_pairs(
    mobile: Sequence[Sequence[float]],
    target: Sequence[Sequence[float]],
    weights: Optional[Sequence[float]] = None,
    *,
    degeneracy_tolerance: float = 1.0e-8,
) -> RigidFit:
    """Fit a proper rigid transform mapping ``mobile`` onto ``target``."""
    return fit_rigid_transform(
        mobile, target, weights=weights, degeneracy_tolerance=degeneracy_tolerance
    )


def fit_row_vectors(
    mobile,
    reference,
    *,
    allow_degenerate: bool = False,
    require_unique_rotation: bool = False,
    uniqueness_tolerance: float = 1.0e-8,
):
    """Return ``(rotation_3x3, shift_3)`` in row-vector convention (``xyz @ rotation + shift``).

    Delegates non-degenerate fits to ``pymolplugins.core.math3d.fit_rigid_transform``
    so all rigid fits across ``alignment``, ``annotation``, and ``collections``
    share a single proper-rotation solver.
    """
    import numpy as np

    mobile_arr = np.asarray(mobile, dtype=float)
    ref_arr = np.asarray(reference, dtype=float)
    if (
        mobile_arr.ndim != 2
        or ref_arr.ndim != 2
        or mobile_arr.shape != ref_arr.shape
        or mobile_arr.shape[1] != 3
        or len(mobile_arr) < 3
    ):
        raise ValueError("At least 3 corresponding 3D points are required")
    if not (np.isfinite(mobile_arr).all() and np.isfinite(ref_arr).all()):
        raise GeometryError("anchor points contain non-finite coordinates")

    if require_unique_rotation:
        src_center = mobile_arr.mean(axis=0)
        dst_center = ref_arr.mean(axis=0)
        _, singular, _ = np.linalg.svd(
            (mobile_arr - src_center).T @ (ref_arr - dst_center)
        )
        if float(singular[1]) <= uniqueness_tolerance:
            raise GeometryError("corresponding points cannot define a unique rotation")

    try:
        fit = fit_rigid_transform(mobile_arr.tolist(), ref_arr.tolist())
    except GeometryError:
        if not allow_degenerate:
            raise
        src_center = mobile_arr.mean(axis=0)
        dst_center = ref_arr.mean(axis=0)
        left, _, right = np.linalg.svd(
            (mobile_arr - src_center).T @ (ref_arr - dst_center)
        )
        correction = np.eye(3)
        correction[2, 2] = 1.0 if float(np.linalg.det(left @ right)) >= 0.0 else -1.0
        rotation = left @ correction @ right
        return rotation, dst_center - src_center @ rotation

    matrix = np.asarray(fit.matrix, dtype=float).reshape((4, 4))
    return matrix[:3, :3].T.copy(), matrix[:3, 3].copy()


def _ttt(api, name: str) -> Optional[Tuple[float, ...]]:
    value = api.get_object_ttt(name, quiet=1)
    return tuple(value) if value is not None else None


def _compose_object_ttt(api, name: str, delta_matrix: Sequence[float]) -> None:
    """Left-multiply ``name``'s object TTT by row-major homogeneous ``delta_matrix``."""
    baseline = _ttt(api, name)
    composed = mat4_multiply(delta_matrix, ttt_to_homogeneous(baseline))
    # PyMOL 3.1: homogeneous_to_ttt() already writes post-translation into [3,7,11].
    api.set_object_ttt(name, homogeneous_to_ttt(composed), quiet=1)


def _expand_native_leaves(api, name: str, existing: Set[str]) -> List[str]:
    """Expand an object or native group (including CGOs & nested sub-groups) to leaf names."""
    if name not in existing:
        return []
    if _safe_object_type(api, name) != "object:group":
        return [name]
    members = _native_group_closure(api, name)
    return [
        member
        for member in members
        if member in existing and _safe_object_type(api, member) != "object:group"
    ]


def _resolve_scene_leaf_targets(
    api,
    scene: SceneRegistry,
    targets: Sequence[str],
    *,
    cascade_derived: bool,
) -> List[str]:
    """Pre-validate all targets + DERIVED + native-group closures and return unique leaves."""
    existing = set(api.get_names("objects"))
    ordered_roots: List[str] = []
    seen_roots: Set[str] = set()
    for target_name in targets:
        scene.verify_mutable(api, target_name, "align")
        if target_name not in seen_roots:
            seen_roots.add(target_name)
            ordered_roots.append(target_name)
        if cascade_derived:
            for child in scene.children_of(target_name, recursive=True, derived_only=True):
                scene.verify_mutable(api, child.name, "align")
                if child.name not in seen_roots:
                    seen_roots.add(child.name)
                    ordered_roots.append(child.name)

    leaves: List[str] = []
    seen_leaves: Set[str] = set()
    for item in ordered_roots:
        if item not in existing:
            continue
        if _safe_object_type(api, item) == "object:group":
            members = _native_group_closure(api, item)
            for member in members:
                if member not in existing:
                    continue
                rec = scene.get(member)
                if rec is None:
                    raise UnregisteredObjectError(
                        f"Group {item!r} contains unregistered member {member!r}"
                    )
                scene.verify_mutable(api, member, "align")
                if _safe_object_type(api, member) != "object:group" and member not in seen_leaves:
                    seen_leaves.add(member)
                    leaves.append(member)
        elif item not in seen_leaves:
            seen_leaves.add(item)
            leaves.append(item)
    return leaves


def apply_alignment(
    api,
    spec: AlignmentSpec,
    *,
    scene: Optional[SceneRegistry] = None,
) -> AlignmentResult:
    """Execute Stage 0 ``POSE`` rigid alignment without modifying visual state."""
    api = _default_api(api)
    method = str(spec.method).strip().lower()
    if method == AlignmentMethod.KABSCH_PROTEIN.value:
        mobile_sel = object_scope(spec.mobile, spec.mobile_selection)
        target_sel = object_scope(spec.target, spec.target_selection)
        if min(
            api.count_atoms(mobile_sel, state=spec.state),
            api.count_atoms(target_sel, state=spec.state),
        ) < 3:
            raise ValueError("Both structures need at least three protein Cα atoms")
        pairs = protein_ca_anchor_pairs(
            api, mobile_sel, target_sel, spec.mobile, spec.target, state=spec.state
        )
        unit = "Cα"
    elif method == AlignmentMethod.KABSCH_LIGAND.value:
        mobile_sel = object_scope(spec.mobile, spec.mobile_selection)
        target_sel = object_scope(spec.target, spec.target_selection)
        pairs = ligand_anchor_pairs(
            selection_coordinates(api, f"({mobile_sel}) and not hydro", state=spec.state),
            selection_coordinates(api, f"({target_sel}) and not hydro", state=spec.state),
        )
        unit = "heavy atoms"
    else:
        raise ValueError(
            f"Unsupported Stage 0 rigid alignment method {spec.method!r}; "
            "expected 'kabsch_protein' or 'kabsch_ligand'"
        )

    mobile_pts, target_pts = zip(*pairs)
    fit = fit_rigid_transform(mobile_pts, target_pts)
    matrix = validate_rigid_matrix(fit.matrix)
    targets = tuple(dict.fromkeys(spec.move_targets or (spec.mobile,)))

    moved: List[str] = []
    with CameraGuard(api, spec.camera_policy):
        if scene is not None:
            leaves = _resolve_scene_leaf_targets(
                api, scene, targets, cascade_derived=spec.cascade_derived
            )
            inverse = _invert_rigid_matrix(matrix)
            applied_leaves: List[str] = []
            try:
                for leaf in leaves:
                    scene.apply_transform(api, leaf, matrix, cascade=False)
                    applied_leaves.append(leaf)
                    moved.append(leaf)
            except Exception:
                for leaf in reversed(applied_leaves):
                    try:
                        scene.apply_transform(api, leaf, inverse, cascade=False)
                    except Exception:
                        pass
                raise
        else:
            existing = set(api.get_names("objects"))
            leaves = []
            seen: Set[str] = set()
            for target_name in targets:
                for member in _expand_native_leaves(api, target_name, existing):
                    if member not in seen:
                        seen.add(member)
                        leaves.append(member)
            baselines = [(leaf, _ttt(api, leaf)) for leaf in leaves]
            identity_ttt = homogeneous_to_ttt(identity4())
            applied_baselines: List[Tuple[str, Optional[Tuple[float, ...]]]] = []
            try:
                for leaf, baseline in baselines:
                    _compose_object_ttt(api, leaf, matrix)
                    applied_baselines.append((leaf, baseline))
                    moved.append(leaf)
            except Exception:
                for leaf, baseline in reversed(applied_baselines):
                    try:
                        api.set_object_ttt(leaf, baseline or identity_ttt, quiet=1)
                    except Exception:
                        pass
                raise

    return AlignmentResult(
        spec=spec,
        matrix=matrix,
        rmsd_after=fit.rmsd_after,
        rmsd_before=fit.rmsd_before,
        matched_atoms=len(pairs),
        moved_objects=tuple(moved),
        unit=unit,
    )


class ReversiblePoseSession:
    """Track reversible Stage 0 TTT transforms for one owner and its derived products."""

    def __init__(self) -> None:
        self.owner: Optional[str] = None
        self.delta: Optional[Tuple[float, ...]] = None
        self.moved: Dict[str, Tuple[Optional[Tuple[float, ...]], Optional[Tuple[float, ...]]]] = {}
        self.identities: Dict[str, str] = {}
        self.types: Dict[str, str] = {}

    def restore_transform(self, api) -> None:
        """Restore every moved object whose TTT, type, and molecule identity still match."""
        objects = set(api.get_names("objects"))
        identity_ttt = homogeneous_to_ttt(identity4())
        for name, (baseline, applied) in self.moved.items():
            if name not in objects or _ttt(api, name) != applied:
                continue
            live_type = _safe_object_type(api, name)
            recorded_type = self.types.get(name)
            if recorded_type and live_type and live_type != recorded_type:
                continue
            if name in self.identities:
                if (
                    live_type != "object:molecule"
                    or molecule_identity(api, name, create=False) != self.identities[name]
                ):
                    continue
            api.set_object_ttt(name, baseline or identity_ttt, quiet=1)
        self.moved.clear()
        self.identities.clear()
        self.types.clear()
        self.owner = self.delta = None

    def move_products(
        self,
        api,
        owner: str,
        products: Iterable[str],
        *,
        scene: Optional[SceneRegistry] = None,
    ) -> Tuple[str, ...]:
        """Apply the active ``delta`` to ``products`` (and any scene ``DERIVED`` children)."""
        if owner != self.owner or self.delta is None:
            return ()
        matrix = validate_rigid_matrix(self.delta)
        existing = set(api.get_names("objects"))
        raw_candidates: List[str] = list(products)
        if scene is not None and owner in scene:
            for child in scene.children_of(owner, recursive=True, derived_only=True):
                if child.name not in raw_candidates:
                    raw_candidates.append(child.name)

        expanded_candidates: List[str] = []
        seen_candidates: Set[str] = set()
        for item in raw_candidates:
            if item not in existing:
                continue
            if _safe_object_type(api, item) == "object:group":
                try:
                    members = _expand_native_leaves(api, item, existing)
                except ExternalObjectError:
                    continue
            else:
                members = [item]
            for member in members:
                if member not in seen_candidates:
                    seen_candidates.add(member)
                    expanded_candidates.append(member)

        moved_now: List[str] = []
        for name in expanded_candidates:
            if name not in existing or _safe_object_type(api, name) == "object:group":
                continue
            if scene is not None and name in scene:
                rec = scene.get(name)
                if rec is not None and rec.role is SceneRole.EXTERNAL:
                    continue
                try:
                    scene.verify_mutable(api, name, "move_products")
                except (ExternalObjectError, StaleObjectError):
                    continue
            obj_type = _safe_object_type(api, name)
            identity = molecule_identity(api, name) if obj_type == "object:molecule" else None
            # Never re-apply delta to an already-moved object of the same identity/type
            # (a changed TTT on the same molecule means the user edited its pose).
            if (
                name in self.moved
                and self.identities.get(name) == identity
                and self.types.get(name, obj_type) == obj_type
            ):
                continue
            baseline = _ttt(api, name)
            _compose_object_ttt(api, name, matrix)
            self.moved[name] = (baseline, _ttt(api, name))
            self.types[name] = obj_type
            if identity is not None:
                self.identities[name] = identity
            else:
                self.identities.pop(name, None)
            moved_now.append(name)
        return tuple(moved_now)


def bake_object_pose(api, name: str, *, state: int = 1) -> None:
    """Bake displayed world pose into atomic coordinates and reset object matrices."""
    api = _default_api(api)
    selection = f"%{name}"
    coords = api.get_coords(selection, state=state)
    api.matrix_reset(name, state=state, mode=1)
    api.matrix_reset(name, state=state, mode=2)
    api.load_coords(coords, selection, state=state)


def style_comparison_overlay(api, name: str, color: str, is_reference: bool = False) -> None:
    """Apply comparison overlay styling to a disposable copy."""
    api = _default_api(api)
    api.hide("everything", name)
    api.show("cartoon", f"%{name} and polymer")
    api.show("sticks", f"%{name} and not polymer and not solvent")
    api.color(color, name)
    api.set("cartoon_transparency", 0.0 if is_reference else 0.45, name)


def align_comparison_copy(
    api,
    overlay: ComparisonOverlay,
    target: str,
    method: str,
    mobile_filter: str,
    target_filter: str,
) -> float:
    """Align a comparison overlay copy onto ``target`` using ``method`` (returns RMSD)."""
    api = _default_api(api)
    token = uuid4().hex[:12]
    trial = f"sa_compare_{token}"
    mobile_mask = f"sa_compare_mobile_{token}"
    target_mask = f"sa_compare_reference_{token}"
    target_copy = f"sa_compare_target_{token}"
    pairs = f"sa_compare_pairs_{token}"
    fitted = False
    with CameraGuard(api, CameraPolicy.NEVER):
        try:
            api.create(trial, f"%{overlay.name}", source_state=1, target_state=1, zoom=0)
            bake_object_pose(api, trial)
            api.disable(trial)
            api.select(mobile_mask, mobile_filter, state=1)
            api.select(
                target_mask,
                f"{molecular_scope(api, target)} and ({target_filter})",
                state=1,
            )
            api.create(target_copy, f"%{target_mask}", source_state=1, target_state=1, zoom=0)
            api.disable(target_copy)
            bake_object_pose(api, target_copy)
            mobile = f"%{trial} and %{mobile_mask}"
            reference = f"%{target_copy}"
            counts = (api.count_atoms(mobile), api.count_atoms(reference))
            if min(counts) < 3:
                raise ValueError("Each selection needs at least three atoms.")
            if method == "pair_fit":
                if counts[0] != counts[1]:
                    raise ValueError("Atom order requires equal selection sizes.")
                rmsd = api.pair_fit(mobile, reference, quiet=1)
            elif method == "fit":
                rmsd = api.fit(
                    mobile,
                    reference,
                    mobile_state=1,
                    target_state=1,
                    matchmaker=0,
                    cycles=0,
                    object=pairs,
                    quiet=1,
                )
                if rmsd >= 0 and len(api.get_raw_alignment(pairs)) < 3:
                    raise ValueError("Fewer than three atom identifiers matched.")
            elif method in ("align", "super"):
                with preserve_alignment_selections(api):
                    rmsd, matched, *_ = getattr(api, method)(
                        mobile, reference, mobile_state=1, target_state=1, quiet=1
                    )
                if matched < 3:
                    raise ValueError("Fewer than three atoms aligned.")
            else:
                raise ValueError(f"Unsupported comparison alignment method: {method!r}")
            if not isfinite(rmsd) or rmsd < 0:
                raise ValueError("PyMOL could not align these selections.")
            style_comparison_overlay(api, trial, overlay.color)
            fitted = True
        finally:
            api.delete(mobile_mask)
            api.delete(target_mask)
            api.delete(target_copy)
            api.delete(pairs)
            if not fitted:
                api.delete(trial)
        # PyMOL can retain selection references after deleting an aligned object.
        # Keep fresh native names while the list retains the same candidate ID.
        api.delete(overlay.name)
        overlay.name = trial
        api.enable(trial)
    return float(rmsd)


@dataclass(frozen=True)
class ComparisonAlignmentSpec:
    """Reusable Stage 0 alignment configuration for comparison overlay copies."""

    reference: str
    method: str
    mobile_filter: str
    target_filter: str

    def apply(self, overlay: ComparisonOverlay, *, api=None) -> float:
        return align_comparison_copy(
            api,
            overlay,
            self.reference,
            self.method,
            self.mobile_filter,
            self.target_filter,
        )
