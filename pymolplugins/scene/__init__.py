"""Layer 0 scene kernel: object roles, ownership registry, and pipeline contracts.

This package is strictly UI-agnostic (zero Qt imports) and depends only on the
Python standard library and ``pymolplugins.core``.
"""

from .identity import (
    IDENTITY_PROPERTY_KEY,
    molecule_identity,
    reset_molecule_identity,
)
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
    StaleObjectError,
    UnregisteredObjectError,
)
from .roles import (
    CameraPolicy,
    ReferenceViewPolicy,
    SceneObject,
    SceneRole,
    TargetScope,
)
from .signatures import (
    molecule_signature,
)

__all__ = (
    "CameraGuard",
    "CameraPolicy",
    "CyclicOwnershipError",
    "ExternalObjectError",
    "IDENTITY_PROPERTY_KEY",
    "ObjectPresentationState",
    "OverlaySpec",
    "ReferenceViewPolicy",
    "SceneError",
    "SceneObject",
    "SceneRegistry",
    "SceneRole",
    "Stage",
    "StaleObjectError",
    "TargetScope",
    "UnregisteredObjectError",
    "ViewSpec",
    "effective_base_view",
    "molecule_identity",
    "molecule_signature",
    "reset_molecule_identity",
)
