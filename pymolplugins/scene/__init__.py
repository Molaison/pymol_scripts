"""Layer 0 scene kernel: object roles, ownership registry, and pipeline contracts.

This package is strictly UI-agnostic (zero Qt imports) and depends only on the
Python standard library and ``pymolplugins.core``.
"""

from .pipeline import (
    CameraGuard,
    ObjectPresentationState,
    OverlaySpec,
    Stage,
    ViewSpec,
    effective_base_view,
)
from .registry import (
    CyclicOwnershipError,
    ExternalObjectError,
    SceneError,
    SceneRegistry,
)
from .roles import (
    CameraPolicy,
    ReferenceViewPolicy,
    SceneObject,
    SceneRole,
    TargetScope,
)

__all__ = (
    "CameraGuard",
    "CameraPolicy",
    "CyclicOwnershipError",
    "ExternalObjectError",
    "ObjectPresentationState",
    "OverlaySpec",
    "ReferenceViewPolicy",
    "SceneError",
    "SceneObject",
    "SceneRegistry",
    "SceneRole",
    "Stage",
    "TargetScope",
    "ViewSpec",
    "effective_base_view",
)
