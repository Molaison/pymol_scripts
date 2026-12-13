"""Real Stage 1 BaseView handlers binding SceneReconciler to presentation.presets."""

from __future__ import annotations

from typing import Mapping, Optional

from pymolplugins.scene import SceneObject, ViewSpec

from .presets import (
    VIEW_DEFAULT_OPTIONS,
    prepare_review_command,
    show_preset_command,
)
from .reconciler import SceneReconciler


BUILTIN_HANDLER_VIEWS = ("overview", "interface", "membrane", "mass", "chain_surface")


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
