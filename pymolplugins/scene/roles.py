"""Canonical scene object roles, policies, and declarative target scopes."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from typing import FrozenSet, Iterable, Mapping, Optional


class SceneRole(str, Enum):
    """Semantic role of an object inside a PyMOL scene."""

    PRIMARY = "primary"
    REFERENCE = "reference"
    OVERLAY = "overlay"
    DERIVED = "derived"
    EXTERNAL = "external"


class ReferenceViewPolicy(str, Enum):
    """How a REFERENCE object reacts when the PRIMARY object's BaseView changes."""

    INHERIT_PRIMARY = "inherit_primary"
    KEEP_OWN = "keep_own"
    HIDDEN = "hidden"


class CameraPolicy(str, Enum):
    """Whether rendering an object is allowed to move the PyMOL camera."""

    ALLOW = "allow"
    NEVER = "never"


def default_camera_policy(role: SceneRole) -> CameraPolicy:
    """Return the constitutional default camera policy for a role."""
    if role is SceneRole.PRIMARY:
        return CameraPolicy.ALLOW
    return CameraPolicy.NEVER


def default_reference_policy(role: SceneRole) -> Optional[ReferenceViewPolicy]:
    """Return the default reference view policy (only applicable to REFERENCE)."""
    if role is SceneRole.REFERENCE:
        return ReferenceViewPolicy.INHERIT_PRIMARY
    return None


@dataclass(frozen=True)
class SceneObject:
    """Immutable metadata record for a scene object tracked by SceneRegistry.

    Note: ``view_policy`` remains ``None`` when not explicitly pinned on the
    object so ``effective_base_view`` can cleanly honor per-render
    ``ObjectPresentationState.reference_policy`` overrides.
    """

    name: str
    role: SceneRole
    owner: str = ""
    parent: Optional[str] = None
    camera_policy: Optional[CameraPolicy] = None
    view_policy: Optional[ReferenceViewPolicy] = None
    instance_id: Optional[str] = None
    tags: FrozenSet[str] = field(default_factory=frozenset)
    metadata: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        cleaned_name = str(self.name or "").strip()
        if not cleaned_name:
            raise ValueError("SceneObject.name must be a non-empty string")
        object.__setattr__(self, "name", cleaned_name)

        if not isinstance(self.role, SceneRole):
            raise TypeError(f"role must be SceneRole, got {type(self.role).__name__}")

        cleaned_parent = str(self.parent).strip() if self.parent is not None else None
        if cleaned_parent == "":
            cleaned_parent = None
        if self.role is SceneRole.DERIVED and cleaned_parent is None:
            raise ValueError(
                f"DERIVED SceneObject {cleaned_name!r} must declare a non-empty parent"
            )
        if cleaned_parent == cleaned_name:
            raise ValueError(f"SceneObject {cleaned_name!r} cannot be its own parent")
        object.__setattr__(self, "parent", cleaned_parent)

        cam = (
            default_camera_policy(self.role)
            if self.camera_policy is None
            else self.camera_policy
        )
        if not isinstance(cam, CameraPolicy):
            raise TypeError(
                f"camera_policy must be CameraPolicy, got {type(cam).__name__}"
            )
        if self.role is SceneRole.EXTERNAL and cam is not CameraPolicy.NEVER:
            raise ValueError("EXTERNAL objects must always use CameraPolicy.NEVER")
        object.__setattr__(self, "camera_policy", cam)

        if self.view_policy is not None:
            if not isinstance(self.view_policy, ReferenceViewPolicy):
                raise TypeError(
                    "view_policy must be ReferenceViewPolicy or None, "
                    f"got {type(self.view_policy).__name__}"
                )
            if self.role is not SceneRole.REFERENCE:
                raise ValueError(
                    f"view_policy is only valid for REFERENCE objects, not {self.role.value}"
                )

        if self.instance_id is not None:
            object.__setattr__(self, "instance_id", str(self.instance_id))

        object.__setattr__(self, "owner", str(self.owner or "").strip())
        object.__setattr__(self, "tags", frozenset(str(tag) for tag in self.tags))
        object.__setattr__(self, "metadata", dict(self.metadata))

    def with_instance_id(self, instance_id: Optional[str]) -> "SceneObject":
        return replace(self, instance_id=instance_id)


@dataclass(frozen=True)
class TargetScope:
    """Declarative filter selecting which registered objects an operation affects.

    When ``include_derived=True``, DERIVED descendants of matched parents are
    included by ownership cascade regardless of their own tags.
    """

    roles: FrozenSet[SceneRole]
    owner: Optional[str] = None
    include_derived: bool = False
    required_tags: FrozenSet[str] = field(default_factory=frozenset)

    @classmethod
    def for_roles(
        cls,
        *roles: SceneRole,
        owner: Optional[str] = None,
        include_derived: bool = False,
        required_tags: Iterable[str] = (),
    ) -> "TargetScope":
        if not roles:
            raise ValueError("TargetScope requires at least one SceneRole")
        return cls(
            roles=frozenset(roles),
            owner=owner,
            include_derived=include_derived,
            required_tags=frozenset(required_tags),
        )

    def matches(self, obj: SceneObject) -> bool:
        """Return True if ``obj`` is directly selected by this scope."""
        if obj.role is SceneRole.EXTERNAL and SceneRole.EXTERNAL not in self.roles:
            return False
        if obj.role not in self.roles:
            return False
        if self.owner is not None and obj.owner != self.owner:
            return False
        if self.required_tags and not self.required_tags.issubset(obj.tags):
            return False
        return True
