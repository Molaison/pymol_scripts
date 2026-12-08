"""Compatibility re-export for ``pymolplugins.presentation.bundle_view``.

Note: keeps this module's own ``__file__`` alongside ``annotation/_bundle_skill``
for legacy callers resolving ``Path(bundle_view.__file__).with_name("_bundle_skill")``
while preserving exact object identities with ``pymolplugins.presentation.bundle_view``.
"""

from weakref import WeakKeyDictionary as _WeakKeyDictionary

_prior_legends = globals().get("_BUNDLE_LEGENDS")

from pymolplugins.presentation.bundle_view import (
    BundleMembraneLayer,
    BundleViewRequest,
    CandidateCavity,
    CavityRender,
    SKILL_MODULES,
    _BUNDLE_LEGENDS,
    _SKILL_ROOT,
    _bundle_cavity,
    _draw_bundle,
    _draw_bundle_membrane,
    _draw_interface_labels,
    _ligand_renderer,
    _load_skill,
    _prepare_bundle_assets,
    _read_membrane_assets,
    _read_sidecars,
    _relative_asset,
    _show_bundle_legend,
    _skill_imports,
    bundle_matches_table,
    bundle_table_name,
    clear_bundle_legend,
    draw_candidate_cavity,
    prepare_bundle_view,
    prepare_candidate_cavity,
)

if (
    isinstance(_prior_legends, _WeakKeyDictionary)
    and _prior_legends is not _BUNDLE_LEGENDS
):
    for _api, _legend in list(_prior_legends.items()):
        _BUNDLE_LEGENDS.setdefault(_api, _legend)
del _prior_legends

__all__ = [
    "BundleMembraneLayer",
    "BundleViewRequest",
    "CandidateCavity",
    "CavityRender",
    "SKILL_MODULES",
    "bundle_matches_table",
    "bundle_table_name",
    "clear_bundle_legend",
    "draw_candidate_cavity",
    "prepare_bundle_view",
    "prepare_candidate_cavity",
]
