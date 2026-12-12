"""Studio condition and segment layers shared by the board and 3D preview."""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any, Optional


_COLORS = {
    "HELIX": (0.62, 0.36, 0.82),
    "PAIR": (0.61, 0.36, 0.78),
    "PAIRED": (0.61, 0.36, 0.78),
    "UNPAIRED": (0.07, 0.60, 0.65),
    "SHEET": (0.87, 0.54, 0.17),
    "STRAND": (0.87, 0.54, 0.17),
    "LOOP": (0.07, 0.60, 0.65),
    "COIL": (0.07, 0.60, 0.65),
    "sequence": (0.26, 0.55, 0.76),
    "coordinate": (0.27, 0.56, 0.37),
    "hotspot": (0.89, 0.33, 0.22),
    "hbond": (0.04, 0.55, 0.63),
    "pistack": (0.52, 0.43, 0.74),
    "pication": (0.52, 0.43, 0.74),
    "saltbridge": (0.82, 0.28, 0.44),
    "hydrophobic": (0.81, 0.54, 0.22),
    "metal_coord": (0.34, 0.60, 0.37),
    "segment": (0.36, 0.62, 0.76),
    "restraints": (0.82, 0.28, 0.44),
}
_FALLBACK = (0.23, 0.47, 0.68)
_STATES = {
    "HELIX": "螺旋",
    "SHEET": "折叠片",
    "STRAND": "链状折叠",
    "LOOP": "环",
    "COIL": "无规卷曲",
    "PAIR": "配对",
    "PAIRED": "配对",
    "UNPAIRED": "未配对",
}
_UNITS = {"atoms": " 原子", "residues": " 残基", "chains": " 链", "groups": " 组", "pairs": " 对"}
@dataclass(frozen=True)
class Layer:
    key: str
    label: str
    value: str
    indices: tuple = ()
    color: tuple = _FALLBACK
    segment: tuple = ()
    position: tuple = ()
    pair: tuple = ()
    atom_level: bool = False
    raw_value: object = None
    chain: str = ""
    editable: bool = True
    draft: bool = False
    layer_id: str = ""


def _freeze_value(value: Any) -> Any:
    """Convert mutable containers into hashable tuples for frozen Layer storage."""
    if isinstance(value, list):
        return tuple(_freeze_value(item) for item in value)
    if isinstance(value, tuple):
        return tuple(_freeze_value(item) for item in value)
    if isinstance(value, dict):
        return tuple(sorted((str(k), _freeze_value(v)) for k, v in value.items()))
    return value


def _unique_layer_id(base_id: str, used: set[str]) -> str:
    if base_id not in used:
        used.add(base_id)
        return base_id
    suffix = 2
    while f"{base_id}:{suffix}" in used:
        suffix += 1
    candidate = f"{base_id}:{suffix}"
    used.add(candidate)
    return candidate


def _indices(item: dict[str, Any], size: int) -> tuple[int, ...]:
    return tuple(
        dict.fromkeys(
            i for i in item.get("atom_indices", ())
            if type(i) is int and 0 <= i < size
        )
    )


def _value(value: Any) -> str:
    if isinstance(value, bool):
        return "已启用" if value else "已取消"
    if isinstance(value, (tuple, list)):
        return ", ".join(map(str, value))
    return str(value)


def _vector(value: Any) -> tuple[float, ...]:
    if (
        isinstance(value, (list, tuple))
        and len(value) == 3
        and all(type(n) in (int, float) and isfinite(n) for n in value)
    ):
        return tuple(float(n) for n in value)
    return ()


_REMOVABLE_SPECIAL_KEYS = {
    "restraints",
    "index_group",
    "coordinate_group",
    "chain_centroid",
    "centroid",
    "internal_coordinate",
    "internal_coords",
}
_REMOVABLE_CONDITION_KINDS = {
    "mask",
    "enum",
    "scalar",
    "integer",
    "text",
    "vector3",
    "pair",
}


def _entry_values(entry: dict[str, Any]) -> list[dict[str, Any]]:
    raw_values = entry.get("values")
    if raw_values:
        return list(raw_values)
    return [entry]


def _entry_richness(entry: dict[str, Any], size: int) -> tuple[int, int, int, int, int]:
    values = _entry_values(entry)
    per_item_counts = [len(_indices(item, size)) for item in values if isinstance(item, dict)]
    total_indices = sum(per_item_counts)
    has_valid_indices = 1 if total_indices > 0 else 0
    has_explicit_values = 1 if entry.get("values") else 0
    has_direct_indices = 1 if _indices(entry, size) else 0
    return (
        has_valid_indices,
        total_indices,
        has_explicit_values,
        has_direct_indices,
        len(values),
    )


def _is_layer_editable(
    key: str,
    spec: dict[str, Any],
    specs_provided: bool,
    *,
    indices: tuple[int, ...],
    chain: str,
    pair: tuple[Any, ...],
) -> bool:
    if key == "segment":
        return False
    if spec.get("editable") is False:
        return False
    if not indices and not chain and not pair:
        return False

    kind = spec.get("kind")
    if key == "restraints":
        return len(indices) == 2 or len(pair) == 2
    if spec.get("group_editor") or key in ("index_group", "coordinate_group"):
        return bool(indices)
    if (kind == "vector3" and spec.get("level") == "chain") or key in ("chain_centroid", "centroid"):
        return bool(chain)
    if kind == "operation" or key in ("internal_coordinate", "internal_coords"):
        return key in ("internal_coordinate", "internal_coords") and bool(indices)
    if specs_provided and not spec and key not in _REMOVABLE_SPECIAL_KEYS:
        return False
    if spec:
        if kind not in _REMOVABLE_CONDITION_KINDS:
            return False
        if kind == "pair":
            return len(indices) == 2
        return bool(indices)
    return bool(indices) or bool(chain)


def layers_for_view(view: dict[str, Any], specs: Optional[dict[str, Any]] = None) -> tuple[Layer, ...]:
    """Keep server offsets, values, and segment topology tied to one view revision.

    Args:
        view: Server view payload containing ``structure`` and ``atom_ids``.
        specs: Optional capabilities condition specifications map.

    Returns:
        Tuple of immutable ``Layer`` objects with stable ``layer_id`` values.
    """
    specs_provided = bool(specs)
    specs = specs or {}
    structure = view["structure"]
    size = len(view["atom_ids"])
    layers: list[Layer] = []
    used_ids: set[str] = set()
    editors = structure.get("condition_editors", {})
    centroids = {
        key: [entry for entry in rows if _vector(entry.get("target"))]
        for key, rows in editors.get("centroids", {}).items()
    }
    seen = {key for key, rows in centroids.items() if rows}
    grouped_entries: dict[str, list[dict[str, Any]]] = {}
    for entry in [*view.get("annotations", ()), *structure.get("condition_details", ())]:
        if isinstance(entry, dict) and entry.get("name"):
            grouped_entries.setdefault(entry["name"], []).append(entry)

    for key, candidates in grouped_entries.items():
        if key in seen:
            continue
        seen.add(key)
        entry = max(candidates, key=lambda item: _entry_richness(item, size))
        spec = specs.get(key, {})
        raw_values = entry.get("values")
        synthesized = not raw_values
        values = list(raw_values) if raw_values else [entry]
        for item in values:
            if not isinstance(item, dict):
                continue
            raw = item.get("value")
            name = entry.get("label", key)
            choices = spec.get("values") or {}
            token = next(
                (str(choice).upper() for choice, value in choices.items() if raw == value),
                str(raw).upper(),
            )
            if key == "na_ss_state" and token == "LOOP":
                token = "UNPAIRED"
            if spec.get("kind") == "mask" or isinstance(raw, bool):
                text = "已取消索引" if spec.get("invert_mask") else "已应用"
            else:
                item_label = "" if synthesized else (item.get("label") or "")
                text = _STATES.get(token) or item_label or (_value(raw) if raw is not None else "")
            count = item.get("count", entry.get("count", 0))
            indices = _indices(item, size)
            if not indices and synthesized:
                indices = _indices(entry, size)
            unit = "atoms" if ("atom_indices" in item or (synthesized and "atom_indices" in entry)) else entry.get("unit")
            amount = f"{count}{_UNITS.get(unit, '')}"
            if not indices and count:
                amount += " · 无定位信息"
            color = _COLORS.get(token, _COLORS.get(key, _FALLBACK))
            atom_level = entry.get("level", spec.get("level")) == "atom"
            chain_name = str(item.get("chain") or entry.get("chain") or "")
            editable = _is_layer_editable(
                key,
                spec,
                specs_provided,
                indices=indices,
                chain=chain_name,
                pair=(),
            )
            lid = _unique_layer_id(f"{key}:{token}", used_ids)
            layers.append(
                Layer(
                    key,
                    name,
                    f"{text} · {amount}".strip(" ·"),
                    indices,
                    color,
                    atom_level=atom_level,
                    raw_value=_freeze_value(raw),
                    chain=chain_name,
                    editable=editable,
                    draft=False,
                    layer_id=lid,
                )
            )

    chains = structure.get("sequence") or ()
    for chain in chains:
        chain_id = str(chain["chain_id"])
        items = chain.get("items", ())
        anchors = [_indices(item, size) if item.get("kind") == "residue" else () for item in items]
        seg_index = 0
        for index, item in enumerate(items):
            if item.get("kind") != "segment":
                continue
            before = next((x for x in reversed(anchors[:index]) if x), ())
            after = next((x for x in anchors[index + 1:] if x), ())
            minimum, maximum = item["minimum"], item["maximum"]
            realized = item.get("realized_length")
            count = min(24, (minimum + maximum + 1) // 2)
            indices = _indices(item, size)
            lid = _unique_layer_id(f"segment:{chain_id}:{seg_index}", used_ids)
            seg_index += 1
            layer = Layer(
                "segment",
                f"{chain_id} · 可变片段",
                f"{minimum}–{maximum} 残基 · " + (f"已展开 {realized}" if realized else f"示意 {count} 点"),
                indices,
                _COLORS["segment"],
                () if realized else (before, after, count),
                raw_value=(minimum, maximum, realized),
                chain=chain_id,
                editable=False,
                draft=False,
                layer_id=lid,
            )
            layers.append(layer)

    for key, rows in centroids.items():
        spec = specs.get(key, {})
        for entry in rows:
            target = _vector(entry["target"])
            chain_id = str(entry["chain"])
            pair = (_vector(entry.get("current")), target)
            editable = _is_layer_editable(
                key,
                spec,
                specs_provided,
                indices=(),
                chain=chain_id,
                pair=pair,
            )
            lid = _unique_layer_id(f"{key}:{chain_id}", used_ids)
            layers.append(
                Layer(
                    key,
                    f"{chain_id} · 质心目标",
                    _value(target),
                    color=(0.51, 0.29, 0.72),
                    position=target,
                    pair=pair,
                    raw_value=target,
                    chain=chain_id,
                    editable=editable,
                    draft=False,
                    layer_id=lid,
                )
            )

    for r_index, entry in enumerate(editors.get("restraints", ())):
        indices = _indices(entry, size)
        if not indices:
            indices = _indices({"atom_indices": [entry.get("atom1"), entry.get("atom2")]}, size)
        raw_target = entry.get("target", entry.get("distance", ""))
        text = entry.get("label") or _value(raw_target)
        restraint_token = (
            str(entry["id"])
            if entry.get("id") is not None
            else (f"{indices[0]}-{indices[1]}" if len(indices) >= 2 else str(r_index))
        )
        lid = _unique_layer_id(f"restraints:{restraint_token}", used_ids)
        layers.append(
            Layer(
                "restraints",
                "距离约束",
                text,
                indices,
                _COLORS["restraints"],
                raw_value=_freeze_value(raw_target),
                editable=len(indices) == 2,
                draft=False,
                layer_id=lid,
            )
        )

    for key, count in structure.get("condition_counts", {}).items():
        if count and key not in seen:
            lid = _unique_layer_id(f"{key}:summary", used_ids)
            layers.append(
                Layer(
                    key,
                    key,
                    f"{count} · 服务端未提供定位",
                    raw_value=count,
                    editable=False,
                    draft=False,
                    layer_id=lid,
                )
            )
    return tuple(layers)
