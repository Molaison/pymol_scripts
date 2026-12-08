"""Stage 3 reference context finish and reversible per-object appearance snapshots."""

from __future__ import annotations

from typing import Callable, Iterable, Optional, Union

from pymolplugins.scene import ViewSpec, molecule_identity

from .colors import REP_COLOR_SETTINGS, _setting_index
from . import registry as _registry_mod


REFERENCE_OVERLAY_TRANSPARENCY = 0.65
REFERENCE_COLORS = ("yelloworange", "skyblue", "violet", "teal", "salmon", "slate")
REFERENCE_VIEW_SETTINGS = (
    *REP_COLOR_SETTINGS,
    "cartoon_transparency",
    "stick_transparency",
    "transparency",
    "sphere_transparency",
    "cartoon_side_chain_helper",
)


def reference_color(index: int) -> str:
    """Return a deterministic context color for the Nth reference track."""
    return REFERENCE_COLORS[index % len(REFERENCE_COLORS)]


def _resolve_view_spec(view: Union[ViewSpec, str, None]) -> Optional[ViewSpec]:
    if isinstance(view, ViewSpec):
        return view
    if isinstance(view, str) and view:
        return _registry_mod.DEFAULT_VIEW_REGISTRY.get(view)
    return None


def _safe_object_type(api, name: str) -> str:
    if not hasattr(api, "get_type"):
        return ""
    try:
        return str(api.get_type(name) or "")
    except Exception:
        return ""


def apply_reference_finish(
    api,
    name: str,
    view: Union[ViewSpec, str, None],
    color: str,
    overlay_names: Iterable[str] = (),
    *,
    transparency: float = REFERENCE_OVERLAY_TRANSPARENCY,
    apply_tint: bool = True,
) -> None:
    """Apply Stage 3 translucent context finish to a REFERENCE object.

    Driven declaratively by ``ViewSpec.tint_reference_context``. When the caller
    already assigned an explicit color via ``StructureColorLayer``, pass
    ``apply_tint=False`` so there is a single authoritative color owner.
    """
    spec = _resolve_view_spec(view)
    if apply_tint and spec is not None and spec.tint_reference_context and color:
        api.set("cartoon_color", color, name)
        api.color(color, f"%{name} and elem C")
    for setting_name in ("cartoon_transparency", "stick_transparency"):
        api.set(setting_name, transparency, name)
    for overlay in overlay_names:
        if _safe_object_type(api, overlay) == "object:cgo":
            api.set("cgo_transparency", transparency, overlay)
        else:
            api.set("stick_transparency", transparency, overlay)
            current = api.get_setting_float("transparency", overlay)
            api.set("transparency", max(transparency, current), overlay)


class AppearanceSnapshot:
    """Reversible per-atom color/rep and object-setting snapshot keyed by identity."""

    def __init__(
        self,
        api,
        name: str,
        *,
        settings: Iterable[str] = REFERENCE_VIEW_SETTINGS,
    ) -> None:
        self.name = name
        self.identity = molecule_identity(api, name)
        self.atoms = {}
        self.atom_cartoon_colors = {}
        if self.identity is not None:
            api.iterate(
                f"%{name}",
                "atoms[index] = (color, reps)",
                space={"atoms": self.atoms},
            )
            try:
                api.iterate(
                    f"%{name}",
                    "cartoon_colors[index] = s.cartoon_color",
                    space={"cartoon_colors": self.atom_cartoon_colors},
                )
            except Exception:
                self.atom_cartoon_colors = {}
        observed = {
            index: value for index, _, value in (api.get_object_settings(name) or ())
        }
        self.settings = {}
        for key in settings:
            try:
                idx = _setting_index(api, key)
            except KeyError:
                continue
            self.settings[key] = observed.get(idx)

    def restore(
        self,
        api,
        name: Optional[str] = None,
        *,
        cleanup: Optional[Callable[[], None]] = None,
    ) -> bool:
        """Restore captured settings and per-atom reps/colors if identity still matches."""
        target = self.name if name is None else name
        if cleanup is not None:
            cleanup()
        if (
            self.identity is None
            or target not in (api.get_names("objects") or ())
            or molecule_identity(api, target, create=False) != self.identity
        ):
            return False
        for key, value in self.settings.items():
            if value is None:
                api.unset(key, target, quiet=1)
            else:
                api.set(key, value, target)
        api.alter(
            f"%{target}",
            "color, reps = atoms.get(index, (color, reps))",
            space={"atoms": self.atoms},
        )
        if self.atom_cartoon_colors:
            current_cc = {}
            try:
                api.iterate(
                    f"%{target}",
                    "current_cc[index] = s.cartoon_color",
                    space={"current_cc": current_cc},
                )
            except Exception:
                current_cc = {}
            if current_cc:
                restore_buckets = {}
                for index, saved in self.atom_cartoon_colors.items():
                    if index in current_cc and current_cc[index] != saved:
                        bucket_key = int(saved) if isinstance(saved, int) else None
                        restore_buckets.setdefault(bucket_key, []).append(index)
                for color_val, ids in restore_buckets.items():
                    atom_sel = f"%{target} and index " + "+".join(map(str, ids))
                    if color_val is None:
                        api.unset("cartoon_color", atom_sel, quiet=1)
                    else:
                        api.set("cartoon_color", color_val, atom_sel)
        api.rebuild(f"%{target}")
        return True
