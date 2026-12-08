"""Central registry tracking scene objects, roles, and cascading ownership."""

from __future__ import annotations

from collections import deque
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .roles import CameraPolicy, ReferenceViewPolicy, SceneObject, SceneRole, TargetScope


class SceneError(RuntimeError):
    """Base error for invalid scene registry operations."""


class CyclicOwnershipError(SceneError):
    """Raised when registering or traversing a cyclic parent relationship."""


class ExternalObjectError(SceneError):
    """Raised when a destructive or mutating action targets an EXTERNAL object."""


def _existing_names(api) -> Set[str]:
    try:
        return set(api.get_names("all") or ())
    except TypeError:
        return set(api.get_names() or ())


def _apply_matrix_to_object(api, name: str, matrix: Sequence[float]) -> None:
    """Apply a 16-element homogeneous 4x4 transform matrix to one PyMOL object."""
    values = list(matrix)
    if len(values) != 16:
        raise ValueError(f"Expected 16-element 4x4 matrix, got {len(values)} elements")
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


class SceneRegistry:
    """Tracks managed PyMOL objects, semantic roles, and parent->DERIVED trees.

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

    def register(self, obj: SceneObject) -> SceneObject:
        """Register or update a SceneObject after checking ownership invariants."""
        self._assert_acyclic(obj.name, obj.parent)
        self._objects[obj.name] = obj
        return obj

    def register_derived(
        self,
        name: str,
        parent: str,
        *,
        owner: Optional[str] = None,
        tags: Iterable[str] = (),
        metadata: Optional[Dict[str, object]] = None,
    ) -> SceneObject:
        """Convenience helper to register a DERIVED object bound to ``parent``."""
        parent_record = self._objects.get(parent)
        resolved_owner = (
            owner
            if owner is not None
            else (parent_record.owner if parent_record is not None else "")
        )
        obj = SceneObject(
            name=name,
            role=SceneRole.DERIVED,
            owner=resolved_owner,
            parent=parent,
            camera_policy=CameraPolicy.NEVER,
            tags=frozenset(tags),
            metadata=metadata or {},
        )
        return self.register(obj)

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
        self, parent: str, *, recursive: bool = True
    ) -> Tuple[SceneObject, ...]:
        """Return direct or recursive child objects owned by ``parent`` (BFS order)."""
        result: List[SceneObject] = []
        queue: deque[str] = deque([parent])
        seen: Set[str] = {parent}
        while queue:
            current = queue.popleft()
            for obj in self._objects.values():
                if obj.parent == current and obj.name not in seen:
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
                for child in self.children_of(obj.name, recursive=True):
                    if child.role is SceneRole.DERIVED and child.name not in seen:
                        seen.add(child.name)
                        matched.append(child)
        return tuple(matched)

    def set_reference_policy(
        self, name: str, policy: ReferenceViewPolicy
    ) -> SceneObject:
        """Update the ReferenceViewPolicy of a registered REFERENCE object."""
        obj = self._objects.get(name)
        if obj is None:
            raise KeyError(f"Unknown scene object: {name!r}")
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
            tags=obj.tags,
            metadata=obj.metadata,
        )
        self._objects[name] = updated
        return updated

    def unregister(self, name: str, *, cascade: bool = True) -> Tuple[str, ...]:
        """Remove registry records without mutating PyMOL objects."""
        removed: List[str] = []
        if cascade:
            for child in reversed(self.children_of(name, recursive=True)):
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

    def _guard_mutable(self, name: str, operation: str) -> Optional[SceneObject]:
        obj = self._objects.get(name)
        if obj is not None and obj.role is SceneRole.EXTERNAL:
            raise ExternalObjectError(
                f"Refusing to {operation} EXTERNAL object {name!r}"
            )
        return obj

    def set_enabled(
        self, api, name: str, enabled: bool, *, cascade: bool = True
    ) -> Tuple[str, ...]:
        """Enable or disable ``name`` and optionally its DERIVED descendants."""
        self._guard_mutable(name, "toggle visibility of")
        targets = [name]
        if cascade:
            targets.extend(
                child.name
                for child in self.children_of(name, recursive=True)
                if child.role is SceneRole.DERIVED
            )
        existing = _existing_names(api)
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
        """Apply a Stage 0 rigid 4x4 transform to ``name`` and its DERIVED children."""
        self._guard_mutable(name, "transform")
        targets = [name]
        if cascade:
            targets.extend(
                child.name
                for child in self.children_of(name, recursive=True)
                if child.role is SceneRole.DERIVED
            )
        existing = _existing_names(api)
        moved: List[str] = []
        for target in targets:
            if target in existing:
                _apply_matrix_to_object(api, target, matrix)
                moved.append(target)
        return tuple(moved)

    def delete(
        self, api, name: str, *, cascade: bool = True
    ) -> Tuple[str, ...]:
        """Delete ``name`` (and DERIVED children first) from both PyMOL and registry."""
        self._guard_mutable(name, "delete")
        order: List[str] = []
        if cascade:
            for child in reversed(self.children_of(name, recursive=True)):
                if child.role is SceneRole.EXTERNAL:
                    raise ExternalObjectError(
                        f"Refusing to delete EXTERNAL child {child.name!r} of {name!r}"
                    )
                order.append(child.name)
        order.append(name)

        existing = _existing_names(api)
        deleted: List[str] = []
        for target in order:
            if target in existing:
                api.delete(target)
                deleted.append(target)
            self._objects.pop(target, None)
        return tuple(deleted)

    def prune_missing(
        self, api, *, delete_orphaned_derived: bool = False
    ) -> Tuple[str, ...]:
        """Drop registry records whose PyMOL objects no longer exist.

        When a parent disappears externally, its DERIVED descendants are also
        unregistered (and deleted from PyMOL if ``delete_orphaned_derived=True``).
        """
        existing = _existing_names(api)
        missing = [name for name in list(self._objects) if name not in existing]
        pruned: List[str] = []
        for name in missing:
            if name not in self._objects:
                continue
            orphans = [
                child
                for child in reversed(self.children_of(name, recursive=True))
                if child.role is SceneRole.DERIVED
            ]
            for orphan in orphans:
                if delete_orphaned_derived and orphan.name in existing:
                    api.delete(orphan.name)
                    existing.discard(orphan.name)
                if orphan.name in self._objects:
                    del self._objects[orphan.name]
                    pruned.append(orphan.name)
            del self._objects[name]
            pruned.append(name)
        return tuple(pruned)
