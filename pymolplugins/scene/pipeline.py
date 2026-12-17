"""Layer 0 contracts for the 4-stage deterministic presentation pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
from typing import FrozenSet, List, Mapping, Optional, Tuple

from .roles import CameraPolicy, ReferenceViewPolicy, SceneObject, SceneRole


class Stage(IntEnum):
    """Canonical ordering of scene mutations.

    Stage 0 modifies spatial coordinates only; Stages 1-3 modify visual state only.
    """

    POSE = 0
    BASE_VIEW = 1
    OVERLAY = 2
    FINISH = 3


@dataclass(frozen=True)
class ViewSpec:
    """Declarative capability contract for a Stage 1 BaseView."""

    id: str
    title: str
    supports_reference: bool = True
    preserve_heteroatom_colors: bool = False
    tint_reference_context: bool = True
    allows_camera_focus: bool = True
    tags: FrozenSet[str] = field(default_factory=frozenset)
    independent_representation: bool = False

    def __post_init__(self) -> None:
        if not str(self.id or "").strip():
            raise ValueError("ViewSpec.id must be non-empty")
        if not str(self.title or "").strip():
            raise ValueError("ViewSpec.title must be non-empty")


@dataclass(frozen=True)
class OverlaySpec:
    """Declarative contract for a composable Stage 2 semantic overlay."""

    id: str
    title: str
    priority: int = 100
    applies_to_roles: FrozenSet[SceneRole] = field(
        default_factory=lambda: frozenset({SceneRole.PRIMARY})
    )

    def __post_init__(self) -> None:
        if not str(self.id or "").strip():
            raise ValueError("OverlaySpec.id must be non-empty")
        if not str(self.title or "").strip():
            raise ValueError("OverlaySpec.title must be non-empty")


@dataclass(frozen=True)
class ObjectPresentationState:
    """Declarative visual intent for a single managed object."""

    base_view_id: Optional[str] = None
    overlays: Tuple[str, ...] = ()
    color_override: Optional[str] = None
    style_preset: Optional[str] = None
    reference_policy: ReferenceViewPolicy = ReferenceViewPolicy.INHERIT_PRIMARY


def effective_base_view(
    obj: SceneObject,
    obj_state: ObjectPresentationState,
    primary_state: Optional[ObjectPresentationState],
    view_specs: Mapping[str, ViewSpec],
) -> Optional[str]:
    """Resolve the active Stage 1 BaseView id for ``obj`` without ad-hoc branches.

    Constitutional rules:
    - EXTERNAL objects are never rendered by the pipeline (returns None).
    - PRIMARY objects use their own ``base_view_id``.
    - REFERENCE objects follow their explicit ``obj.view_policy`` if set,
      otherwise ``obj_state.reference_policy``:
        * HIDDEN          -> None
        * KEEP_OWN        -> obj_state.base_view_id
        * INHERIT_PRIMARY -> primary_state.base_view_id iff the corresponding
                             ViewSpec declares ``supports_reference=True``
    - OVERLAY / DERIVED objects use their own explicit ``base_view_id`` if set.
    """
    if obj.role is SceneRole.EXTERNAL:
        return None
    if obj.role is SceneRole.PRIMARY:
        return obj_state.base_view_id
    if obj.role is SceneRole.REFERENCE:
        policy = (
            obj.view_policy
            if obj.view_policy is not None
            else obj_state.reference_policy
        )
        if policy is ReferenceViewPolicy.HIDDEN:
            return None
        if policy is ReferenceViewPolicy.KEEP_OWN:
            return obj_state.base_view_id
        if primary_state is None or not primary_state.base_view_id:
            return None
        spec = view_specs.get(primary_state.base_view_id)
        if spec is None or not spec.supports_reference:
            return None
        return spec.id
    return obj_state.base_view_id


class CameraGuard:
    """Guarantee that operations under CameraPolicy.NEVER cannot alter PyMOL's camera.

    Supports safe re-entrant nesting via an internal LIFO snapshot stack.
    """

    def __init__(self, api, policy: CameraPolicy) -> None:
        self._api = api
        self._policy = policy
        self._saved_views: List[object] = []

    def __enter__(self) -> "CameraGuard":
        if self._policy is CameraPolicy.NEVER and hasattr(self._api, "get_view"):
            self._saved_views.append(self._api.get_view())
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if self._saved_views and hasattr(self._api, "set_view"):
            saved = self._saved_views.pop()
            try:
                self._api.set_view(saved, animate=0)
            except TypeError:
                self._api.set_view(saved)
        return False
