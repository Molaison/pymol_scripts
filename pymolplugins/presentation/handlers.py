"""Real Stage 1 BaseView handlers binding SceneReconciler to presentation.presets."""

from __future__ import annotations

from functools import partial
from typing import Mapping, Optional

from pymolplugins.scene import ObjectPresentationState, SceneObject, ViewSpec

from .presets import (
    VIEW_DEFAULT_OPTIONS,
    prepare_review_command,
    quick_view_command,
    show_preset_command,
)
from .reconciler import SceneReconciler


BUILTIN_HANDLER_VIEWS = ("overview", "interface", "membrane", "mass", "chain_surface")


def quick_view_commands(name, views, radius, mass_chain, *, all_interactions=False):
    """Build the ordered commands for a candidate or its references."""
    return {
        view: quick_view_command(view, name, radius, mass_chain, all_interactions=all_interactions)
        for view in views
    }


def prepare_quick_views(api, commands, warnings):
    """Capture each selected view once and commit the base and overlays together."""
    jobs = {}
    for view, command in commands.items():
        try:
            source, _, compute, draw = prepare_review_command(command, api)
        except ValueError as exc:
            if len(commands) == 1:
                raise
            warnings.append(f"{view} skipped · {exc}")
            continue
        jobs[view] = compute, draw
    if not jobs:
        raise ValueError("No selected view applies to this structure")
    base, *overlays = jobs

    def compute_layers():
        return {key: compute() if compute else None for key, (compute, _) in jobs.items()}

    def render(data, reconciler, *, reference_color="", color_override=None):
        results = []

        def draw_layer(key):
            results.append(jobs[key][1](data[key]))

        state = ObjectPresentationState(
            base_view_id=base, overlays=tuple(overlays), color_override=color_override
        )
        reconciler.reconcile_object(
            api, source, state, primary_state=state, reference_color=reference_color,
            precomputed_view_draw=lambda: draw_layer(base),
            precomputed_overlay_draws={key: partial(draw_layer, key) for key in overlays},
        )
        return results

    return source, compute_layers, render


def _build_command(
    view_id: str,
    obj: SceneObject,
    defaults: Mapping[str, object],
) -> str:
    opts = dict(VIEW_DEFAULT_OPTIONS)
    for key in opts:
        if key in defaults:
            opts[key] = defaults[key]
        if key in obj.metadata:
            opts[key] = obj.metadata[key]
    return show_preset_command(
        view_id,
        obj.name,
        mode=opts["mode"],
        radius=opts["radius"],
        scope=opts["scope"],
        target_chain=opts["target_chain"],
        binder_chain=opts["binder_chain"],
        surface=opts["surface"],
        transparency=opts["transparency"],
        nucleic=opts["nucleic"],
        cutoff=opts["cutoff"],
        all_interactions=opts["all_interactions"],
    )


def make_preset_view_handler(
    view_id: str,
    *,
    defaults: Optional[Mapping[str, object]] = None,
):
    """Return a Stage 1 ViewHandler executing ``presentation.presets`` for ``view_id``."""
    base_defaults = dict(defaults or {})

    def _handler(api, obj: SceneObject, spec: ViewSpec):
        command = _build_command(view_id, obj, base_defaults)
        _, _, compute, draw = prepare_review_command(command, api)
        data = compute() if compute is not None else None
        draw(data)
        return None

    return _handler


def register_builtin_view_handlers(
    reconciler: SceneReconciler,
    *,
    defaults: Optional[Mapping[str, object]] = None,
) -> SceneReconciler:
    """Register the built-in structure view handlers."""
    for view_id in BUILTIN_HANDLER_VIEWS:
        if view_id in reconciler.views:
            reconciler.register_view_handler(
                view_id,
                make_preset_view_handler(view_id, defaults=defaults),
            )
    return reconciler
