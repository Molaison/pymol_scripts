"""Deterministic 4-stage scene reconciler eliminating N x M view special cases."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple
from weakref import WeakKeyDictionary

from pymolplugins.core.pymol_display import display_updates
from pymolplugins.scene import (
    CameraGuard,
    ExternalObjectError,
    ObjectPresentationState,
    ReferenceViewPolicy,
    SceneObject,
    SceneRegistry,
    SceneRole,
    StaleObjectError,
    UnregisteredObjectError,
    ViewSpec,
    effective_base_view,
    molecule_identity,
)

from . import registry as _registry_mod
from .colors import StructureColorLayer, _tracked_settings
from .reference_style import AppearanceSnapshot, ViewRemoval, apply_reference_finish
from .registry import OverlayRegistry, ViewRegistry


ViewHandler = Callable[[object, SceneObject, ViewSpec], Optional[Iterable[str]]]
OverlayHandler = Callable[
    [object, SceneObject, Optional[ViewSpec]], Optional[Iterable[str]]
]

# Weak per-PyMOL-cmd index of reconciler-managed DERIVED object names so
# loaded_molecules() excludes view artifacts across dialogs and CLI calls.
_ACTIVE_DERIVED_BY_API: "WeakKeyDictionary[object, Dict[int, Set[str]]]" = (
    WeakKeyDictionary()
)


def active_reconciler_derived(api) -> Set[str]:
    """Return all currently tracked reconciler DERIVED names for ``api``."""
    try:
        buckets = _ACTIVE_DERIVED_BY_API.get(api)
    except TypeError:
        return set()
    if not buckets:
        return set()
    return set().union(*buckets.values())


def _existing_objects(api) -> Set[str]:
    try:
        return set(api.get_names("objects") or ())
    except TypeError:
        return set(api.get_names() or ())


def _enabled_objects(api) -> Set[str]:
    try:
        return set(api.get_names("objects", enabled_only=1) or ())
    except TypeError:
        return _existing_objects(api)


def _object_type(api, name: str) -> str:
    if not hasattr(api, "get_type"):
        return ""
    try:
        return str(api.get_type(name) or "")
    except Exception:
        return ""


@dataclass(frozen=True)
class ReconcileOutcome:
    """Structured summary of one reconciled scene object."""

    name: str
    role: SceneRole
    applied_view: Optional[str]
    applied_overlays: Tuple[str, ...]
    derived_objects: Tuple[str, ...]
    hidden: bool = False
    invalid_colors: Tuple[str, ...] = ()


class SceneReconciler:
    """Evaluate Stage 1 (BaseView) -> Stage 2 (Overlays) -> Stage 3 (Finish).

    Constitutional guarantees:
    - Never mutates EXTERNAL, unregistered, or stale-replaced objects.
    - Enforces CameraGuard for every non-PRIMARY object (CameraPolicy.NEVER).
    - Restores identity-verified baseline before re-rendering or clearing a view
      (stripping pre-existing StructureColorLayer overrides from fresh baselines).
    - Commits derived object swaps atomically: new DERIVED records register
      before obsolete ones are deleted; rollback removes only objects created
      during the failing call and preserves prior derived artifacts & color
      ownership intact.
    - Tracks derived instance identities so deleting obsolete artifacts never
      removes a user molecule loaded under the same name.
    - Tracks only real PyMOL objects (``get_names("objects")``), never named
      selections, as DERIVED children.
    - Symmetrically records and restores per-object visibility across HIDDEN.
    """

    def __init__(
        self,
        scene: SceneRegistry,
        *,
        views: Optional[ViewRegistry] = None,
        overlays: Optional[OverlayRegistry] = None,
        color_layer: Optional[StructureColorLayer] = None,
    ) -> None:
        self.scene = scene
        self.views = _registry_mod.DEFAULT_VIEW_REGISTRY if views is None else views
        self.overlays = (
            _registry_mod.DEFAULT_OVERLAY_REGISTRY if overlays is None else overlays
        )
        self.color_layer = (
            color_layer if color_layer is not None else StructureColorLayer()
        )
        self._view_handlers: Dict[str, ViewHandler] = {}
        self._overlay_handlers: Dict[str, OverlayHandler] = {}
        self._snapshots: Dict[str, AppearanceSnapshot] = {}
        self._reconciler_derived: Dict[str, List[str]] = {}
        # parent_name -> {child_name: (recorded_instance_id, recorded_type)}
        self._derived_meta: Dict[str, Dict[str, Tuple[Optional[str], str]]] = {}
        self._color_targets: Dict[str, str] = {}
        self._element_sticks: Set[str] = set()
        # parent_name -> [(obj_name, instance_id, was_enabled), ...]
        self._hidden_states: Dict[str, List[Tuple[str, Optional[str], bool]]] = {}

    def _sync_active_derived_index(self, api) -> None:
        try:
            buckets = _ACTIVE_DERIVED_BY_API.setdefault(api, {})
        except TypeError:
            return
        names: Set[str] = set()
        for children in self._reconciler_derived.values():
            names.update(children)
        if names:
            buckets[id(self)] = names
        else:
            buckets.pop(id(self), None)

    def register_view_handler(self, view_id: str, handler: ViewHandler) -> None:
        self.views.require(view_id)
        self._view_handlers[view_id] = handler

    def register_overlay_handler(
        self, overlay_id: str, handler: OverlayHandler
    ) -> None:
        if overlay_id not in self.overlays:
            raise KeyError(f"Unknown OverlaySpec: {overlay_id!r}")
        self._overlay_handlers[overlay_id] = handler

    def _matches_derived_meta(
        self, api, child: str, meta: Optional[Tuple[Optional[str], str]]
    ) -> bool:
        if meta is None:
            return False
        recorded_id, recorded_type = meta
        live_type = _object_type(api, child)
        if recorded_id is not None:
            return (
                live_type == "object:molecule"
                and molecule_identity(api, child, create=False) == recorded_id
            )
        if recorded_type and live_type and live_type != recorded_type:
            return False
        # Non-molecule derived objects must never match a user molecule created later
        if recorded_type != "object:molecule" and live_type == "object:molecule":
            return False
        return True

    def _delete_derived_names(
        self,
        api,
        names: Sequence[str],
        *,
        meta_map: Optional[Mapping[str, Tuple[Optional[str], str]]] = None,
        allow_newly_created: bool = False,
    ) -> None:
        from pymolplugins.scene.registry import _native_group_closure

        existing = _existing_objects(api)
        lookup = meta_map or {}
        allowed_set = set(names)
        for child in reversed(names):
            if child in self.scene:
                try:
                    self.scene.delete(api, child, cascade=True)
                    existing.discard(child)
                except (StaleObjectError, ExternalObjectError):
                    self.scene.unregister(child, cascade=False)
            elif child in existing:
                if allow_newly_created or self._matches_derived_meta(
                    api, child, lookup.get(child)
                ):
                    if _object_type(api, child) == "object:group":
                        try:
                            members = _native_group_closure(api, child)
                        except ExternalObjectError:
                            continue
                        foreign = [
                            m for m in members if m in existing and m not in allowed_set
                        ]
                        if foreign:
                            # Never delete a group that contains pre-existing or EXTERNAL members.
                            if hasattr(api, "ungroup"):
                                for member in foreign:
                                    api.ungroup(member)
                                remaining = [
                                    m
                                    for m in _native_group_closure(api, child)
                                    if m in existing and m not in allowed_set
                                ]
                                if not remaining:
                                    api.delete(child)
                                    existing.discard(child)
                            continue
                    api.delete(child)
                    existing.discard(child)

    def _delete_reconciler_derived(self, api, name: str) -> None:
        previous = self._reconciler_derived.pop(name, ())
        meta = self._derived_meta.pop(name, {})
        self._delete_derived_names(api, previous, meta_map=meta)
        self._sync_active_derived_index(api)

    def _register_derived(
        self, api, owner_obj: SceneObject, created: Sequence[str]
    ) -> Tuple[str, ...]:
        existing_objs = _existing_objects(api)
        registered: List[str] = []
        meta_bucket: Dict[str, Tuple[Optional[str], str]] = {}
        prior_records: Dict[str, Optional[SceneObject]] = {}
        try:
            for child_name in created:
                if not child_name or child_name == owner_obj.name:
                    continue
                if child_name not in existing_objs:
                    continue
                existing = self.scene.get(child_name)
                if existing is not None and existing.role is SceneRole.EXTERNAL:
                    continue
                prior_records[child_name] = existing
                rec = self.scene.register_derived(
                    child_name,
                    parent=owner_obj.name,
                    api=api,
                    owner=owner_obj.owner,
                    tags=("presentation",),
                )
                registered.append(child_name)
                meta_bucket[child_name] = (rec.instance_id, _object_type(api, child_name))
        except Exception:
            for child_name, prev in prior_records.items():
                if prev is None:
                    self.scene.unregister(child_name, cascade=False)
                else:
                    self.scene.register(prev)
            raise
        self._reconciler_derived[owner_obj.name] = registered
        self._derived_meta[owner_obj.name] = meta_bucket
        self._sync_active_derived_index(api)
        return tuple(registered)

    def _sync_color_layer(self, api) -> Tuple[str, ...]:
        existing = _existing_objects(api)
        targets = {
            name: color
            for name, color in self._color_targets.items()
            if name in existing and color
        }
        elements = {name for name in self._element_sticks if name in existing}
        if not targets and not elements and not self.color_layer.objects:
            return ()
        return self.color_layer.apply(api, targets, element_sticks=elements)

    def _refresh_baseline_snapshot(self, api, name: str) -> Optional[AppearanceSnapshot]:
        """Return an identity-valid baseline snapshot, discarding stale ones."""
        existing_snapshot = self._snapshots.get(name)
        if existing_snapshot is None:
            return None
        live_id = molecule_identity(api, name, create=False)
        if live_id is None or existing_snapshot.identity != live_id:
            self._snapshots.pop(name, None)
            return None
        return existing_snapshot

    def _capture_clean_baseline(self, api, name: str) -> AppearanceSnapshot:
        """Capture baseline snapshot with any active color_layer overrides stripped."""
        snap = AppearanceSnapshot(api, name)
        rec = self.color_layer.objects.get(name)
        if rec is not None:
            rec_id, entries = _tracked_settings(rec)
            if snap.identity is not None and rec_id == snap.identity:
                for key, (_number, original, applied) in entries.items():
                    if key in snap.settings and snap.settings[key] == applied:
                        snap.settings[key] = original
        return snap

    def _restore_hidden_state(self, api, name: str) -> None:
        saved = self._hidden_states.pop(name, None)
        if not saved:
            return
        existing = _existing_objects(api)
        for target, recorded_id, was_enabled in saved:
            if not was_enabled or target not in existing:
                continue
            if recorded_id is not None:
                if (
                    _object_type(api, target) != "object:molecule"
                    or molecule_identity(api, target, create=False) != recorded_id
                ):
                    continue
            if target in self.scene:
                try:
                    self.scene.set_enabled(api, target, True, cascade=False)
                except (StaleObjectError, ExternalObjectError):
                    pass
            else:
                api.enable(target)

    def has_snapshot(self, name: str) -> bool:
        return name in self._snapshots

    def snapshot_for(self, name: str) -> Optional[AppearanceSnapshot]:
        return self._snapshots.get(name)

    def view_intact(self, api, name: str, snapshot: AppearanceSnapshot) -> bool:
        """Check the identity and visibility of an already rendered molecule and its layers."""
        if snapshot is None or snapshot is not self._refresh_baseline_snapshot(api, name):
            return False
        visible = _enabled_objects(api)
        meta = self._derived_meta.get(name, {})
        return name in visible and all(
            child in visible and self._matches_derived_meta(api, child, meta.get(child))
            for child in self._reconciler_derived.get(name, ())
        )

    def apply_color_overrides(
        self,
        api,
        targets: Mapping[str, str],
        *,
        element_sticks: Iterable[str] = (),
    ) -> Tuple[str, ...]:
        """Synchronize workspace-level color overrides through this reconciler's color layer."""
        self._color_targets = {
            name: color for name, color in targets.items()
            if color and name not in self._hidden_states
        }
        self._element_sticks = set(element_sticks).difference(self._hidden_states)
        return self._sync_color_layer(api)

    def restore_color_overrides(
        self, api, names: Optional[Iterable[str]] = None
    ) -> None:
        """Remove and restore color overrides for ``names`` (or all tracked targets)."""
        if names is None:
            self._color_targets.clear()
            self._element_sticks.clear()
            self.color_layer.restore(api, None)
            return
        selected = set(names)
        for name in selected:
            self._color_targets.pop(name, None)
            self._element_sticks.discard(name)
        self.color_layer.restore(api, selected)

    def track_derived(
        self,
        api,
        parent: str,
        names: Sequence[str],
        *,
        tags: Iterable[str] = ("presentation",),
    ) -> Tuple[str, ...]:
        """Register additional DERIVED objects (e.g., async cavity meshes) under ``parent``."""
        owner_obj = self.scene.get(parent)
        if owner_obj is None:
            raise UnregisteredObjectError(
                f"SceneObject {parent!r} is not registered in SceneRegistry"
            )
        existing_objs = _existing_objects(api)
        added: List[str] = []
        bucket = self._reconciler_derived.setdefault(parent, [])
        meta_bucket = self._derived_meta.setdefault(parent, {})
        for child_name in names:
            if not child_name or child_name == parent or child_name not in existing_objs:
                continue
            existing = self.scene.get(child_name)
            if existing is not None and existing.role is SceneRole.EXTERNAL:
                continue
            rec = self.scene.register_derived(
                child_name,
                parent=parent,
                api=api,
                owner=owner_obj.owner,
                tags=tags,
            )
            if child_name not in bucket:
                bucket.append(child_name)
            meta_bucket[child_name] = (rec.instance_id, _object_type(api, child_name))
            added.append(child_name)
        self._sync_active_derived_index(api)
        return tuple(added)

    def restore_object(self, api, name: str) -> bool:
        """Remove reconciler-created DERIVED artifacts and restore snapshot/colors."""
        obj = self.scene.get(name)
        if obj is not None and obj.role is SceneRole.EXTERNAL:
            raise ExternalObjectError(f"Refusing to restore EXTERNAL object {name!r}")
        self._delete_reconciler_derived(api, name)
        self._color_targets.pop(name, None)
        self._element_sticks.discard(name)
        self.color_layer.restore(api, {name})
        restored = False
        snapshot = self._snapshots.pop(name, None)
        if snapshot is not None:
            restored = snapshot.restore_view(api)
        self._restore_hidden_state(api, name)
        return restored

    def restore_all(self, api) -> Tuple[str, ...]:
        """Restore every object previously touched by this reconciler."""
        names = tuple(
            dict.fromkeys(
                [
                    *self._snapshots.keys(),
                    *self._reconciler_derived.keys(),
                    *self._color_targets.keys(),
                    *self._element_sticks,
                    *self._hidden_states.keys(),
                ]
            )
        )
        for name in names:
            self.restore_object(api, name)
        return names

    def reconcile_object(
        self,
        api,
        name: str,
        obj_state: ObjectPresentationState,
        *,
        primary_state: Optional[ObjectPresentationState] = None,
        reference_color: str = "",
        precomputed_view_draw: Optional[Callable[[], Optional[Iterable[str]]]] = None,
        precomputed_overlay_draws: Optional[Mapping[str, Callable[[], None]]] = None,
    ) -> ReconcileOutcome:
        """Deterministically reconcile Stage 1 -> Stage 2 -> Stage 3 for one object."""
        obj = self.scene.verify_mutable(api, name, "reconcile")

        # Handle explicit HIDDEN policy for REFERENCE objects cleanly.
        if obj.role is SceneRole.REFERENCE:
            policy = (
                obj.view_policy
                if obj.view_policy is not None
                else obj_state.reference_policy
            )
            if policy is ReferenceViewPolicy.HIDDEN:
                # Preserve original visibility before hiding if not already hidden.
                if name not in self._hidden_states:
                    enabled_now = _enabled_objects(api)
                    existing_now = _existing_objects(api)
                    reconciler_owned = set(self._reconciler_derived.get(name, ()))
                    affected = [obj] + [
                        child
                        for child in self.scene.children_of(
                            name, recursive=True, derived_only=True
                        )
                        if child.name not in reconciler_owned
                    ]
                    captured_vis = [
                        (
                            item.name,
                            item.instance_id,
                            item.name in enabled_now,
                        )
                        for item in affected
                        if item.name in existing_now
                    ]
                else:
                    captured_vis = self._hidden_states[name]

                self._delete_reconciler_derived(api, name)
                self._color_targets.pop(name, None)
                self._element_sticks.discard(name)
                self.color_layer.restore(api, {name})
                snapshot = self._snapshots.pop(name, None)
                if snapshot is not None:
                    snapshot.restore_view(api)
                self.scene.set_enabled(api, name, False, cascade=True)
                self._hidden_states[name] = captured_vis
                return ReconcileOutcome(
                    name=name,
                    role=obj.role,
                    applied_view=None,
                    applied_overlays=(),
                    derived_objects=(),
                    hidden=True,
                )

        if name not in _existing_objects(api):
            self._delete_reconciler_derived(api, name)
            self._color_targets.pop(name, None)
            self._element_sticks.discard(name)
            self._snapshots.pop(name, None)
            self._hidden_states.pop(name, None)
            self.color_layer.restore(api, {name})
            return ReconcileOutcome(
                name=name,
                role=obj.role,
                applied_view=None,
                applied_overlays=(),
                derived_objects=(),
            )

        view_specs = self.views.as_mapping()
        resolved_view_id = effective_base_view(obj, obj_state, primary_state, view_specs)
        view_spec = self.views.get(resolved_view_id) if resolved_view_id else None
        independent = bool(view_spec and view_spec.independent_representation)

        # Pre-call checkpoint for atomic rollback across 1st and 2nd+ reconciles.
        baseline = self._refresh_baseline_snapshot(api, name)
        pre_call_checkpoint = AppearanceSnapshot(api, name)
        prior_derived = list(self._reconciler_derived.get(name, ()))
        prior_derived_set = set(prior_derived)
        prior_meta = dict(self._derived_meta.get(name, {}))
        prior_color_target = self._color_targets.get(name)
        prior_element_stick = name in self._element_sticks
        prior_hidden_state = (
            list(self._hidden_states[name]) if name in self._hidden_states else None
        )
        raw_color_record = self.color_layer.objects.get(name)
        prior_color_record = (
            (raw_color_record[0], dict(raw_color_record[1]))
            if raw_color_record is not None and len(raw_color_record) == 2
            else raw_color_record
        )

        wants_mutation = bool(
            view_spec is not None or obj_state.overlays or obj_state.color_override
        )
        removal = ViewRemoval(api, baseline, pre_call_checkpoint) if baseline is not None else None
        if baseline is None and wants_mutation:
            baseline = self._capture_clean_baseline(api, name)

        created_names: List[str] = []
        applied_overlays: List[str] = []
        derived_tuple: Tuple[str, ...] = ()
        invalid_colors: Tuple[str, ...] = ()

        with display_updates(api), CameraGuard(api, obj.camera_policy):
            before_objects = _existing_objects(api)
            try:
                # Symmetrically restore visibility when transitioning out of HIDDEN.
                if prior_hidden_state is not None:
                    self._restore_hidden_state(api, name)

                # A complete base draws from the original, while overlays build
                # on the remaining owners. Both undo to the previous appearance.
                if removal is not None:
                    baseline = removal.remaining
                if baseline is not None:
                    start = baseline.original_view(api) if independent else baseline
                    if removal is not None or start is not baseline:
                        start.restore(api, name)

                # Stage 1: BASE_VIEW (mutually exclusive)
                if view_spec is not None:
                    if precomputed_view_draw is not None:
                        explicit = precomputed_view_draw()
                        if explicit:
                            created_names.extend(explicit)
                    else:
                        handler = self._view_handlers.get(view_spec.id)
                        if handler is not None:
                            explicit = handler(api, obj, view_spec)
                            if explicit:
                                created_names.extend(explicit)

                # Stage 2: OVERLAYS (composable, priority-ordered, role-filtered)
                for overlay_spec in self.overlays.ordered(obj_state.overlays):
                    if obj.role not in overlay_spec.applies_to_roles:
                        continue
                    if precomputed_overlay_draws and overlay_spec.id in precomputed_overlay_draws:
                        precomputed_overlay_draws[overlay_spec.id]()
                        applied_overlays.append(overlay_spec.id)
                        continue
                    overlay_handler = self._overlay_handlers.get(overlay_spec.id)
                    if overlay_handler is not None:
                        explicit = overlay_handler(api, obj, view_spec)
                        if explicit:
                            created_names.extend(explicit)
                        applied_overlays.append(overlay_spec.id)

                # Discover ONLY newly created real objects (or explicitly returned
                # objects already owned as prior_derived of this parent). Never
                # claim pre-existing unrelated objects!
                after_objects = _existing_objects(api)
                freshly_created = after_objects - before_objects
                discovered = [
                    item for item in sorted(freshly_created) if item != name
                ]
                explicit_allowed = [
                    item
                    for item in created_names
                    if item in after_objects
                    and item != name
                    and (item in freshly_created or item in prior_derived_set)
                ]
                all_created = list(dict.fromkeys([*explicit_allowed, *discovered]))

                # Stage 3: FINISH & ROLE POLICY (single color owner per object)
                if view_spec is not None and view_spec.preserve_heteroatom_colors:
                    self._element_sticks.add(name)
                else:
                    self._element_sticks.discard(name)

                if obj_state.color_override:
                    self._color_targets[name] = obj_state.color_override
                else:
                    self._color_targets.pop(name, None)

                invalid_colors = self._sync_color_layer(api)

                if obj.role is SceneRole.REFERENCE and view_spec is not None:
                    has_explicit_override = bool(obj_state.color_override)
                    ref_tint = reference_color if not has_explicit_override else ""
                    apply_reference_finish(
                        api,
                        name,
                        view_spec,
                        ref_tint,
                        overlay_names=all_created,
                        apply_tint=not has_explicit_override,
                    )

                # Commit: register new DERIVED records FIRST, then delete superseded ones.
                derived_tuple = self._register_derived(api, obj, all_created)
                new_created_set = set(derived_tuple)
                obsolete = [
                    child for child in prior_derived if child not in new_created_set
                ]
                self._delete_derived_names(api, obsolete, meta_map=prior_meta)

                if removal is not None:
                    removal.commit()
                if wants_mutation:
                    self._snapshots[name] = baseline.track_view(api, independent=independent)
                else:
                    self._snapshots.pop(name, None)
            except Exception:
                # Rollback: remove ONLY objects actually created during this call.
                after_objects = _existing_objects(api)
                freshly_created = after_objects - before_objects
                newly_created = [
                    item
                    for item in sorted(freshly_created)
                    if item not in prior_derived_set and item != name
                ]
                self._delete_derived_names(
                    api, newly_created, allow_newly_created=True
                )
                self._reconciler_derived[name] = prior_derived
                self._derived_meta[name] = prior_meta
                self._sync_active_derived_index(api)

                if prior_color_target is not None:
                    self._color_targets[name] = prior_color_target
                else:
                    self._color_targets.pop(name, None)
                if prior_element_stick:
                    self._element_sticks.add(name)
                else:
                    self._element_sticks.discard(name)

                pre_call_checkpoint.restore(api, name)
                if prior_color_record is not None:
                    self.color_layer.objects[name] = prior_color_record
                else:
                    self.color_layer.objects.pop(name, None)
                if prior_hidden_state is not None:
                    self.scene.set_enabled(api, name, False, cascade=True)
                    self._hidden_states[name] = prior_hidden_state
                raise

        return ReconcileOutcome(
            name=name,
            role=obj.role,
            applied_view=view_spec.id if view_spec is not None else None,
            applied_overlays=tuple(applied_overlays),
            derived_objects=derived_tuple,
            hidden=False,
            invalid_colors=invalid_colors,
        )

    def apply_overlay(
        self,
        api,
        name: str,
        overlay_id: str,
        *,
        view_spec: Optional[ViewSpec] = None,
    ) -> ReconcileOutcome:
        """Apply a single Stage 2 overlay (e.g., async CDRs or cavity) under role & camera policy."""
        obj = self.scene.verify_mutable(api, name, "apply_overlay")
        overlay_spec = self.overlays.get(overlay_id)
        if overlay_spec is None:
            raise KeyError(f"Unknown OverlaySpec: {overlay_id!r}")
        if obj.role not in overlay_spec.applies_to_roles:
            return ReconcileOutcome(
                name=name,
                role=obj.role,
                applied_view=view_spec.id if view_spec is not None else None,
                applied_overlays=(),
                derived_objects=(),
            )
        handler = self._overlay_handlers.get(overlay_id)
        if handler is None:
            return ReconcileOutcome(
                name=name,
                role=obj.role,
                applied_view=view_spec.id if view_spec is not None else None,
                applied_overlays=(),
                derived_objects=(),
            )
        derived_tuple: Tuple[str, ...] = ()
        baseline = self._refresh_baseline_snapshot(api, name)
        pre_call_checkpoint = AppearanceSnapshot(api, name)
        if baseline is None:
            baseline = self._capture_clean_baseline(api, name)

        with display_updates(api), CameraGuard(api, obj.camera_policy):
            before_objects = _existing_objects(api)
            try:
                explicit = handler(api, obj, view_spec) or ()
                after_objects = _existing_objects(api)
                freshly_created = after_objects - before_objects
                discovered = [
                    item for item in sorted(freshly_created) if item != name
                ]
                explicit_allowed = [
                    item
                    for item in explicit
                    if item in freshly_created and item != name
                ]
                created = list(dict.fromkeys([*explicit_allowed, *discovered]))
                if created:
                    derived_tuple = self.track_derived(
                        api, name, created, tags=("overlay", overlay_id)
                    )
            except Exception:
                after_objects = _existing_objects(api)
                newly_created = [
                    item
                    for item in sorted(after_objects - before_objects)
                    if item != name
                ]
                self._delete_derived_names(
                    api, newly_created, allow_newly_created=True
                )
                pre_call_checkpoint.restore(api, name)
                raise
        if name not in self._snapshots:
            self._snapshots[name] = baseline.track_view(api)
        return ReconcileOutcome(
            name=name,
            role=obj.role,
            applied_view=view_spec.id if view_spec is not None else None,
            applied_overlays=(overlay_id,),
            derived_objects=derived_tuple,
        )

    def reconcile_scene(
        self,
        api,
        primary_name: Optional[str],
        states: Mapping[str, ObjectPresentationState],
        *,
        owner: Optional[str] = None,
        reference_colors: Optional[Mapping[str, str]] = None,
    ) -> Dict[str, ReconcileOutcome]:
        """Reconcile PRIMARY first, then REFERENCE and OVERLAY objects deterministically."""
        outcomes: Dict[str, ReconcileOutcome] = {}
        ref_colors = reference_colors or {}
        primary_state = states.get(primary_name) if primary_name else None

        ordered: List[SceneObject] = []
        if primary_name and primary_name in self.scene:
            primary_obj = self.scene.get(primary_name)
            if primary_obj is not None and primary_obj.role is SceneRole.PRIMARY:
                ordered.append(primary_obj)
        for role in (SceneRole.REFERENCE, SceneRole.OVERLAY):
            for obj in self.scene.by_role(role, owner=owner):
                if obj.name not in {item.name for item in ordered}:
                    ordered.append(obj)

        for obj in ordered:
            obj_state = states.get(obj.name, ObjectPresentationState())
            outcomes[obj.name] = self.reconcile_object(
                api,
                obj.name,
                obj_state,
                primary_state=primary_state,
                reference_color=ref_colors.get(obj.name, ""),
            )
        return outcomes
