"""Central registry tracking scene objects, roles, identity, and cascading ownership."""

from __future__ import annotations

from collections import deque
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from pymolplugins.core.math3d import (
    homogeneous_to_ttt,
    identity4,
    mat4_multiply,
    ttt_to_homogeneous,
    validate_rigid_matrix,
)
from pymolplugins.core.pymol_groups import (
    GroupMetadataError,
    direct_children,
    group_parent_snapshot,
    is_group,
)

from .identity import molecule_identity
from .roles import CameraPolicy, ReferenceViewPolicy, SceneObject, SceneRole, TargetScope


class SceneError(RuntimeError):
    """Base error for invalid scene registry operations."""


class CyclicOwnershipError(SceneError):
    """Raised when registering or traversing a cyclic parent relationship."""


class ExternalObjectError(SceneError):
    """Raised when a destructive or mutating action targets an EXTERNAL/unmanaged object."""


class UnregisteredObjectError(SceneError):
    """Raised when a mutating action targets an object not registered in SceneRegistry."""


class StaleObjectError(SceneError):
    """Raised when a registered object name now refers to a different molecule instance."""


def _existing_objects(api) -> Set[str]:
    try:
        return set(api.get_names("objects") or ())
    except TypeError:
        return set(api.get_names() or ())


def _object_type(api, name: str) -> str:
    if not hasattr(api, "get_type"):
        return ""
    try:
        return str(api.get_type(name) or "")
    except Exception:
        return ""


def _read_object_ttt(api, name: str):
    if not hasattr(api, "get_object_ttt"):
        return None
    try:
        return api.get_object_ttt(name, quiet=1)
    except TypeError:
        return api.get_object_ttt(name)


def _apply_ttt_transform(api, name: str, matrix: Sequence[float]) -> None:
    """Compose a homogeneous 4x4 matrix onto an object's TTT (required for CGOs)."""
    existing = _read_object_ttt(api, name)
    base = ttt_to_homogeneous(existing) if existing is not None else identity4()
    composed = mat4_multiply(matrix, base)
    new_ttt = list(homogeneous_to_ttt(composed))
    try:
        api.set_object_ttt(name, new_ttt, quiet=1)
    except TypeError:
        api.set_object_ttt(name, new_ttt)


def _apply_matrix_to_object(api, name: str, matrix: Sequence[float]) -> None:
    """Apply a 16-element homogeneous 4x4 rigid transform matrix by PyMOL object type."""
    values = [float(v) for v in matrix]
    if len(values) != 16:
        raise ValueError(f"Expected 16-element 4x4 matrix, got {len(values)} elements")

    obj_type = _object_type(api, name)
    if obj_type == "object:cgo" or (
        obj_type
        and obj_type not in ("object:molecule", "object:group")
        and hasattr(api, "set_object_ttt")
    ):
        if not hasattr(api, "set_object_ttt"):
            raise SceneError(
                f"Cannot transform {obj_type} {name!r}: API lacks set_object_ttt"
            )
        _apply_ttt_transform(api, name, values)
        return

    if hasattr(api, "transform_object"):
        try:
            api.transform_object(name, values, state=0, homogenous=1)
            return
        except TypeError:
            try:
                api.transform_object(name, values)
                return
            except TypeError:
                pass
    api.transform_selection(f"%{name}", values, state=0, homogenous=1)


def _native_group_closure(api, group_name: str) -> List[str]:
    """Return ALL transitive native group members (nested sub-groups AND leaf objects)."""
    if hasattr(api, "group_members"):
        members: List[str] = []
        queue: deque[str] = deque([group_name])
        seen: Set[str] = {group_name}
        while queue:
            current = queue.popleft()
            for child in api.group_members(current):
                if child in seen:
                    continue
                seen.add(child)
                members.append(child)
                if _object_type(api, child) == "object:group":
                    queue.append(child)
        return members

    if not hasattr(api, "get_session"):
        return []
    try:
        parents = group_parent_snapshot(api)
    except GroupMetadataError as exc:
        raise ExternalObjectError(
            f"Refusing to operate on group {group_name!r}: cannot verify members ({exc})"
        ) from exc

    members = []
    queue = deque([group_name])
    seen = {group_name}
    while queue:
        current = queue.popleft()
        for child in direct_children(current, parents):
            if child in seen:
                continue
            seen.add(child)
            members.append(child)
            if is_group(api, child):
                queue.append(child)
    return members


class SceneRegistry:
    """Tracks managed PyMOL objects, semantic roles, identity, and DERIVED trees.

    All PyMOL-mutating methods accept an explicit ``api`` object (PyMOL ``cmd``
    or a test fake) so registry invariants remain completely testable offline.
    """

    def __init__(self) -> None:
        self._objects: Dict[str, SceneObject] = {}

    def __len__(self) -> int:
        return len(self._objects)

    def __contains__(self, name: str) -> bool:
        return name in self._objects

    def _assert_acyclic(self, name: str, parent: Optional[str]) -> None:
        cursor = parent
        visited: Set[str] = {name}
        while cursor is not None:
            if cursor in visited:
                raise CyclicOwnershipError(
                    f"Cyclic parent relationship detected involving {name!r} -> {parent!r}"
                )
            visited.add(cursor)
            record = self._objects.get(cursor)
            cursor = record.parent if record is not None else None

    def register(self, obj: SceneObject, *, api=None) -> SceneObject:
        """Register or update a SceneObject after checking ownership invariants.

        When ``api`` is provided and ``obj.instance_id`` is unset, binds the
        live molecule identity token automatically.
        """
        self._assert_acyclic(obj.name, obj.parent)
        if api is not None and obj.instance_id is None:
            token = molecule_identity(api, obj.name, create=True)
            if token is not None:
                obj = obj.with_instance_id(token)
        self._objects[obj.name] = obj
        return obj

    def register_derived(
        self,
        name: str,
        parent: str,
        *,
        api=None,
        owner: Optional[str] = None,
        tags: Iterable[str] = (),
        metadata: Optional[Dict[str, object]] = None,
    ) -> SceneObject:
        """Register a DERIVED object bound to an already-registered ``parent``."""
        parent_record = self._objects.get(parent)
        if parent_record is None:
            raise UnregisteredObjectError(
                f"Cannot register DERIVED {name!r} under unregistered parent {parent!r}"
            )
        if parent_record.role is SceneRole.EXTERNAL:
            raise ExternalObjectError(
                f"Cannot attach DERIVED {name!r} to EXTERNAL parent {parent!r}"
            )
        resolved_owner = owner if owner is not None else parent_record.owner
        obj = SceneObject(
            name=name,
            role=SceneRole.DERIVED,
            owner=resolved_owner,
            parent=parent,
            camera_policy=CameraPolicy.NEVER,
            tags=frozenset(tags),
            metadata=metadata or {},
        )
        return self.register(obj, api=api)

    def get(self, name: str) -> Optional[SceneObject]:
        return self._objects.get(name)

    def all_objects(self) -> Tuple[SceneObject, ...]:
        return tuple(self._objects.values())

    def by_role(
        self, role: SceneRole, *, owner: Optional[str] = None
    ) -> Tuple[SceneObject, ...]:
        return tuple(
            obj
            for obj in self._objects.values()
            if obj.role is role and (owner is None or obj.owner == owner)
        )

    def by_owner(self, owner: str) -> Tuple[SceneObject, ...]:
        return tuple(obj for obj in self._objects.values() if obj.owner == owner)

    def children_of(
        self,
        parent: str,
        *,
        recursive: bool = True,
        derived_only: bool = False,
    ) -> Tuple[SceneObject, ...]:
        """Return direct or recursive child objects owned by ``parent`` (BFS order)."""
        result: List[SceneObject] = []
        queue: deque[str] = deque([parent])
        seen: Set[str] = {parent}
        while queue:
            current = queue.popleft()
            for obj in self._objects.values():
                if obj.parent != current or obj.name in seen:
                    continue
                if derived_only and obj.role is not SceneRole.DERIVED:
                    continue
                seen.add(obj.name)
                result.append(obj)
                if recursive:
                    queue.append(obj.name)
        return tuple(result)

    def resolve_scope(self, scope: TargetScope) -> Tuple[SceneObject, ...]:
        """Resolve all objects matched by ``scope`` (optionally expanding DERIVED)."""
        matched: List[SceneObject] = []
        seen: Set[str] = set()
        for obj in self._objects.values():
            if not scope.matches(obj):
                continue
            if obj.name not in seen:
                seen.add(obj.name)
                matched.append(obj)
            if scope.include_derived:
                for child in self.children_of(
                    obj.name, recursive=True, derived_only=True
                ):
                    if child.name not in seen:
                        seen.add(child.name)
                        matched.append(child)
        return tuple(matched)

    def set_reference_policy(
        self, name: str, policy: Optional[ReferenceViewPolicy]
    ) -> SceneObject:
        """Update the ReferenceViewPolicy of a registered REFERENCE object."""
        obj = self._objects.get(name)
        if obj is None:
            raise UnregisteredObjectError(f"Unknown scene object: {name!r}")
        if obj.role is not SceneRole.REFERENCE:
            raise SceneError(
                f"Cannot set ReferenceViewPolicy on {name!r} with role {obj.role.value}"
            )
        updated = SceneObject(
            name=obj.name,
            role=obj.role,
            owner=obj.owner,
            parent=obj.parent,
            camera_policy=obj.camera_policy,
            view_policy=policy,
            instance_id=obj.instance_id,
            tags=obj.tags,
            metadata=obj.metadata,
        )
        self._objects[name] = updated
        return updated

    def unregister(self, name: str, *, cascade: bool = True) -> Tuple[str, ...]:
        """Remove registry records without mutating PyMOL objects."""
        removed: List[str] = []
        if cascade:
            for child in reversed(
                self.children_of(name, recursive=True, derived_only=True)
            ):
                if child.name in self._objects:
                    del self._objects[child.name]
                    removed.append(child.name)
        if name in self._objects:
            del self._objects[name]
            removed.append(name)
        return tuple(removed)

    def clear(self, *, owner: Optional[str] = None) -> Tuple[str, ...]:
        """Unregister all objects (or only objects belonging to ``owner``)."""
        if owner is None:
            names = tuple(self._objects.keys())
            self._objects.clear()
            return names
        names = tuple(name for name, obj in self._objects.items() if obj.owner == owner)
        for name in names:
            self._objects.pop(name, None)
        return names

    def snapshot(self) -> Dict[str, SceneObject]:
        return dict(self._objects)

    def _is_stale(self, api, obj: SceneObject, existing: Set[str]) -> bool:
        if obj.instance_id is None or obj.name not in existing:
            return False
        if _object_type(api, obj.name) != "object:molecule":
            return True
        return molecule_identity(api, obj.name, create=False) != obj.instance_id

    def _guard_mutable(
        self, api, name: str, operation: str, *, existing: Optional[Set[str]] = None
    ) -> SceneObject:
        obj = self._objects.get(name)
        if obj is None:
            raise UnregisteredObjectError(
                f"Refusing to {operation} unregistered object {name!r}"
            )
        if obj.role is SceneRole.EXTERNAL:
            raise ExternalObjectError(
                f"Refusing to {operation} EXTERNAL object {name!r}"
            )
        live = _existing_objects(api) if existing is None else existing
        if self._is_stale(api, obj, live):
            raise StaleObjectError(
                f"Refusing to {operation} replaced object {name!r}: molecule identity changed"
            )
        return obj

    def verify_mutable(self, api, name: str, operation: str = "mutate") -> SceneObject:
        """Verify ``name`` is registered, non-EXTERNAL, and has matching identity."""
        return self._guard_mutable(api, name, operation)

    def _guard_group_delete_safe(
        self, api, group_name: str, planned_deletes: Set[str], existing: Set[str]
    ) -> None:
        if group_name not in existing or _object_type(api, group_name) != "object:group":
            return
        for member in _native_group_closure(api, group_name):
            record = self._objects.get(member)
            if record is not None and self._is_stale(api, record, existing):
                raise StaleObjectError(
                    f"Refusing to delete group {group_name!r} containing replaced member {member!r}"
                )
            if member in planned_deletes:
                continue
            if record is None:
                raise ExternalObjectError(
                    f"Refusing to delete group {group_name!r} containing unmanaged member {member!r}"
                )
            if record.role is SceneRole.EXTERNAL:
                raise ExternalObjectError(
                    f"Refusing to delete group {group_name!r} containing EXTERNAL member {member!r}"
                )
            raise ExternalObjectError(
                f"Refusing to delete group {group_name!r} containing non-owned member {member!r}"
            )

    def set_enabled(
        self, api, name: str, enabled: bool, *, cascade: bool = True
    ) -> Tuple[str, ...]:
        """Enable or disable ``name`` and optionally its DERIVED descendants."""
        existing = _existing_objects(api)
        self._guard_mutable(api, name, "toggle visibility of", existing=existing)
        targets = [name]
        if cascade:
            for child in self.children_of(name, recursive=True, derived_only=True):
                if not self._is_stale(api, child, existing):
                    targets.append(child.name)
        toggled: List[str] = []
        action = api.enable if enabled else api.disable
        for target in targets:
            if target in existing:
                action(target)
                toggled.append(target)
        return tuple(toggled)

    def apply_transform(
        self,
        api,
        name: str,
        matrix: Sequence[float],
        *,
        cascade: bool = True,
    ) -> Tuple[str, ...]:
        """Apply a Stage 0 rigid 4x4 transform to ``name`` and its DERIVED children.

        Validates rigid-matrix invariants and native group ownership BEFORE
        mutating any object, expanding native groups into deduplicated leaf
        targets so members are never double-transformed or moved past guards.
        """
        existing = _existing_objects(api)
        self._guard_mutable(api, name, "transform", existing=existing)
        rigid = validate_rigid_matrix(matrix)

        candidates = [name]
        if cascade:
            for child in self.children_of(name, recursive=True, derived_only=True):
                if not self._is_stale(api, child, existing):
                    candidates.append(child.name)

        leaf_targets: List[str] = []
        seen_targets: Set[str] = set()
        for target in candidates:
            if target not in existing:
                continue
            if _object_type(api, target) == "object:group":
                for member in _native_group_closure(api, target):
                    if member not in existing:
                        continue
                    self._guard_mutable(api, member, "transform", existing=existing)
                    if (
                        _object_type(api, member) != "object:group"
                        and member not in seen_targets
                    ):
                        seen_targets.add(member)
                        leaf_targets.append(member)
            elif target not in seen_targets:
                seen_targets.add(target)
                leaf_targets.append(target)

        for target in leaf_targets:
            _apply_matrix_to_object(api, target, rigid)
        return tuple(leaf_targets)

    def delete(
        self, api, name: str, *, cascade: bool = True
    ) -> Tuple[str, ...]:
        """Delete ``name`` (and DERIVED children first) from both PyMOL and registry."""
        existing = _existing_objects(api)
        self._guard_mutable(api, name, "delete", existing=existing)
        order: List[str] = []
        if cascade:
            for child in reversed(
                self.children_of(name, recursive=True, derived_only=True)
            ):
                if self._is_stale(api, child, existing):
                    raise StaleObjectError(
                        f"Refusing to delete replaced DERIVED object {child.name!r}"
                    )
                order.append(child.name)
        order.append(name)

        planned_deletes = {target for target in order if target in existing}
        for target in order:
            self._guard_group_delete_safe(api, target, planned_deletes, existing)

        deleted: List[str] = []
        for target in order:
            if target in existing:
                api.delete(target)
                deleted.append(target)
                existing.discard(target)
            self._objects.pop(target, None)
        return tuple(deleted)

    def prune_missing(
        self, api, *, delete_orphaned_derived: bool = False
    ) -> Tuple[str, ...]:
        """Atomically drop records whose PyMOL objects vanished or changed identity.

        Computes the full cleanup plan and validates every native group before
        executing any PyMOL deletion or registry mutation.
        """
        existing = _existing_objects(api)
        missing_or_stale = [
            name
            for name, obj in list(self._objects.items())
            if name not in existing or self._is_stale(api, obj, existing)
        ]

        pruned_order: List[str] = []
        pruned_set: Set[str] = set()
        delete_order: List[str] = []
        delete_set: Set[str] = set()

        def _schedule_record(rec_name: str, *, allow_delete: bool) -> None:
            if rec_name not in self._objects:
                return
            obj = self._objects[rec_name]
            if (
                allow_delete
                and delete_orphaned_derived
                and rec_name in existing
                and not self._is_stale(api, obj, existing)
                and rec_name not in delete_set
            ):
                delete_set.add(rec_name)
                delete_order.append(rec_name)
            if rec_name not in pruned_set:
                pruned_set.add(rec_name)
                pruned_order.append(rec_name)

        for root in missing_or_stale:
            if root in pruned_set:
                continue
            for orphan in reversed(
                self.children_of(root, recursive=True, derived_only=True)
            ):
                _schedule_record(orphan.name, allow_delete=True)
            _schedule_record(root, allow_delete=False)

        # Include any DERIVED records whose parent is no longer in the surviving registry.
        changed = True
        while changed:
            changed = False
            for name, obj in list(self._objects.items()):
                if name in pruned_set:
                    continue
                if obj.role is SceneRole.DERIVED and (
                    obj.parent not in self._objects or obj.parent in pruned_set
                ):
                    for descendant in reversed(
                        self.children_of(name, recursive=True, derived_only=True)
                    ):
                        _schedule_record(descendant.name, allow_delete=True)
                    _schedule_record(name, allow_delete=True)
                    changed = True

        # Global atomic pre-validation across all scheduled PyMOL deletions.
        for target in delete_order:
            self._guard_group_delete_safe(api, target, delete_set, existing)

        for target in delete_order:
            if target in existing:
                api.delete(target)
                existing.discard(target)
        for name in pruned_order:
            self._objects.pop(name, None)

        return tuple(pruned_order)
