"""Single-source-of-truth registries for BaseView and Overlay capability specs."""

from __future__ import annotations

from typing import Dict, Iterable, Mapping, Optional, Tuple

from pymolplugins.scene import OverlaySpec, SceneRole, ViewSpec


class ViewRegistry:
    """Registry mapping Stage 1 BaseView ids to declarative ViewSpec contracts."""

    def __init__(self, specs: Iterable[ViewSpec] = ()) -> None:
        self._specs: Dict[str, ViewSpec] = {}
        for spec in specs:
            self.register(spec)

    def register(self, spec: ViewSpec, *, replace: bool = False) -> ViewSpec:
        if not isinstance(spec, ViewSpec):
            raise TypeError(f"Expected ViewSpec, got {type(spec).__name__}")
        if spec.id in self._specs and not replace:
            raise ValueError(f"ViewSpec {spec.id!r} is already registered")
        self._specs[spec.id] = spec
        return spec

    def get(self, view_id: str) -> Optional[ViewSpec]:
        return self._specs.get(view_id)

    def require(self, view_id: str) -> ViewSpec:
        spec = self._specs.get(view_id)
        if spec is None:
            raise KeyError(f"Unknown ViewSpec: {view_id!r}")
        return spec

    def all_specs(self) -> Tuple[ViewSpec, ...]:
        return tuple(self._specs.values())

    def as_mapping(self) -> Mapping[str, ViewSpec]:
        return dict(self._specs)

    def __contains__(self, view_id: str) -> bool:
        return view_id in self._specs

    def __len__(self) -> int:
        return len(self._specs)


class OverlayRegistry:
    """Registry mapping Stage 2 Overlay ids to declarative OverlaySpec contracts."""

    def __init__(self, specs: Iterable[OverlaySpec] = ()) -> None:
        self._specs: Dict[str, OverlaySpec] = {}
        for spec in specs:
            self.register(spec)

    def register(self, spec: OverlaySpec, *, replace: bool = False) -> OverlaySpec:
        if not isinstance(spec, OverlaySpec):
            raise TypeError(f"Expected OverlaySpec, got {type(spec).__name__}")
        if spec.id in self._specs and not replace:
            raise ValueError(f"OverlaySpec {spec.id!r} is already registered")
        self._specs[spec.id] = spec
        return spec

    def get(self, overlay_id: str) -> Optional[OverlaySpec]:
        return self._specs.get(overlay_id)

    def ordered(self, overlay_ids: Iterable[str]) -> Tuple[OverlaySpec, ...]:
        """Return registered specs matching ``overlay_ids`` in deterministic order."""
        seen = set()
        resolved = []
        for overlay_id in overlay_ids:
            if overlay_id in seen:
                continue
            spec = self._specs.get(overlay_id)
            if spec is not None:
                seen.add(overlay_id)
                resolved.append(spec)
        resolved.sort(key=lambda spec: (spec.priority, spec.id))
        return tuple(resolved)

    def all_specs(self) -> Tuple[OverlaySpec, ...]:
        return tuple(
            sorted(self._specs.values(), key=lambda spec: (spec.priority, spec.id))
        )

    def __contains__(self, overlay_id: str) -> bool:
        return overlay_id in self._specs

    def __len__(self) -> int:
        return len(self._specs)


BUILTIN_VIEW_SPECS = (
    ViewSpec(
        id="overview",
        title="Structure overview",
        independent_representation=True,
        supports_reference=True,
        preserve_heteroatom_colors=False,
        tint_reference_context=True,
        allows_camera_focus=True,
        tags=frozenset({"quick_view", "show_preset"}),
    ),
    ViewSpec(
        id="interface",
        title="Interface & pocket",
        independent_representation=True,
        supports_reference=True,
        preserve_heteroatom_colors=True,
        tint_reference_context=True,
        allows_camera_focus=True,
        tags=frozenset({"quick_view", "show_preset", "contacts"}),
    ),
    ViewSpec(
        id="membrane",
        title="Membrane topology",
        supports_reference=True,
        preserve_heteroatom_colors=False,
        tint_reference_context=False,
        allows_camera_focus=True,
        tags=frozenset({"quick_view", "show_preset", "membrane"}),
    ),
    ViewSpec(
        id="mass",
        title="MASS",
        supports_reference=True,
        preserve_heteroatom_colors=False,
        tint_reference_context=False,
        allows_camera_focus=True,
        tags=frozenset({"quick_view", "show_preset"}),
    ),
    ViewSpec(
        id="chain_surface",
        title="Surface by chain",
        supports_reference=True,
        preserve_heteroatom_colors=True,
        tint_reference_context=False,
        allows_camera_focus=False,
        tags=frozenset({"quick_view", "show_preset", "surface"}),
    ),
    ViewSpec(
        id="bundle",
        title="Bundle view",
        supports_reference=False,
        preserve_heteroatom_colors=False,
        tint_reference_context=False,
        allows_camera_focus=True,
        tags=frozenset({"bundle"}),
    ),
    ViewSpec(
        id="bundle_ligand_pocket",
        title="Bundle ligand pocket",
        supports_reference=False,
        preserve_heteroatom_colors=True,
        tint_reference_context=False,
        allows_camera_focus=True,
        tags=frozenset({"bundle", "contacts"}),
    ),
)

SHOW_PRESETS = {spec.id: spec.title for spec in BUILTIN_VIEW_SPECS if "show_preset" in spec.tags}
# Color the molecule (including MASS) before drawing copies of it.
_COPY_ORDER = {"membrane": 1, "chain_surface": 2}
QUICK_VIEW_ORDER = tuple(sorted(SHOW_PRESETS, key=lambda key: _COPY_ORDER.get(key, 0)))
DEFAULT_VIEW_REGISTRY = ViewRegistry(BUILTIN_VIEW_SPECS)
BUILTIN_OVERLAY_SPECS = (
    *(OverlaySpec(id=view, title=DEFAULT_VIEW_REGISTRY.require(view).title,
                  priority=priority, applies_to_roles=frozenset({SceneRole.PRIMARY, SceneRole.REFERENCE}))
      for priority, view in enumerate(QUICK_VIEW_ORDER[1:], start=10)),
    OverlaySpec(
        id="antibody_cdrs",
        title="Antibody CDRs (IMGT)",
        priority=100,
        applies_to_roles=frozenset({SceneRole.PRIMARY}),
    ),
    OverlaySpec(
        id="cavity",
        title="Pocket cavity",
        priority=200,
        applies_to_roles=frozenset({SceneRole.PRIMARY}),
    ),
    OverlaySpec(
        id="plip_contacts",
        title="PLIP interactions",
        priority=300,
        applies_to_roles=frozenset({SceneRole.PRIMARY}),
    ),
)

DEFAULT_OVERLAY_REGISTRY = OverlayRegistry(BUILTIN_OVERLAY_SPECS)


def get_view_spec(
    view_id: str, registry: Optional[ViewRegistry] = None
) -> Optional[ViewSpec]:
    target = DEFAULT_VIEW_REGISTRY if registry is None else registry
    return target.get(view_id)


def view_supports_reference(
    view_id: str, registry: Optional[ViewRegistry] = None
) -> bool:
    spec = get_view_spec(view_id, registry=registry)
    return bool(spec and spec.supports_reference)


def view_preserves_heteroatom_colors(
    view_id: str, registry: Optional[ViewRegistry] = None
) -> bool:
    spec = get_view_spec(view_id, registry=registry)
    return bool(spec and spec.preserve_heteroatom_colors)


def view_tints_reference_context(
    view_id: str, registry: Optional[ViewRegistry] = None
) -> bool:
    spec = get_view_spec(view_id, registry=registry)
    return bool(spec and spec.tint_reference_context)
