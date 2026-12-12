"""Ordered, server-indexed chain tracks and Studio edits. No host dependencies."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import re
from typing import Optional, Sequence

from .layers import layers_for_view
from .recipes import (
    build_role_recipe_ops,
    is_polymer_atom,
    is_segment_atom,
    is_water_atom,
    remap_index_after_delete,
)

PROTEIN = "polypeptide(L)"
ROLE_RECIPES = {
    "fixed": "hold_fixed",
    "backbone": "backbone_only",
    "keep_seq": "keep_sequence",
    "free": "redesign",
}
_ROLES = {(True, True): "fixed", (True, False): "backbone",
          (False, True): "keep_seq", (False, False): "free"}


@dataclass(frozen=True)
class ResidueUnit:
    pos: int
    res_id: str
    ins_code: str
    res_name: str
    atom_indices: tuple[int, ...]
    role: str
    hotspot: bool = False
    unindexed: bool = False

    @property
    def display_label(self) -> str:
        return f"{self.res_id}{self.ins_code}"


@dataclass(frozen=True)
class ContigBlock:
    kind: str
    chain_id: str
    atom_indices: tuple[int, ...] = ()
    start_pos: int = -1
    end_pos: int = -1
    start_resi: str = ""
    end_resi: str = ""
    role: str = ""
    has_hotspot: bool = False
    has_unindexed: bool = False
    residue_count: int = 0
    segment_index: int = -1
    minimum: int = 0
    maximum: int = 0
    realized_length: Optional[int] = None
    before_anchor_idx: Optional[int] = None
    after_anchor_idx: Optional[int] = None
    is_standalone_chain: bool = False
    chain_type: str = PROTEIN
    res_id: str = ""
    res_name: str = ""
    pose_fixed: bool = False
    seq_fixed: bool = False


@dataclass(frozen=True)
class ChainTrack:
    chain_id: str
    kind: str
    residues: tuple[ResidueUnit, ...]
    blocks: tuple[ContigBlock, ...]
    total_residues: int
    summary_text: str


def _atom_groups(atoms_meta):
    """Group in Studio order, never in PyMOL's display order or by numeric resi."""
    chains = defaultdict(list)
    for offset, atom in enumerate(atoms_meta):
        if is_water_atom(atom):
            continue
        chain = str(atom.get("chain", atom.get("chain_id")) or "")
        idx = int(atom.get("index", offset))
        res_id = str(atom.get("res_id", ""))
        ins = str(atom.get("ins_code") or "").strip()
        name = str(atom.get("res_name") or "").strip()
        if is_segment_atom(atom):
            kind = "segment"
        elif is_polymer_atom(atom) or ("is_polymer" not in atom and atom.get("hetatm") is False):
            kind = "residue"
        else:
            kind = "ligand"
        groups = chains[chain]
        key = (kind, res_id, ins, name)
        if not groups or groups[-1]["key"] != key or kind == "segment":
            groups.append(dict(key=key, kind=kind, res_id=res_id, ins_code=ins,
                               res_name=name, atom_indices=[], chain_type=atom.get("chain_type")))
        groups[-1]["atom_indices"].append(idx)
    return chains


def _ordered_items(groups, sequence):
    """Prefer explicit sequence topology, completing missing atoms from the CIF."""
    if not sequence:
        return groups
    by_index = {i: n for n, g in enumerate(groups) for i in g["atom_indices"]}
    unused = set(range(len(groups)))
    ordered = []
    for item in sequence:
        indices = tuple(dict.fromkeys(i for i in item.get("atom_indices") or () if i in by_index))
        matched = {by_index[i] for i in indices if i in by_index}
        if not item.get("atom_indices"):
            # Older views may describe a segment without listing its placeholder.
            match = next((n for n, g in enumerate(groups) if n in unused
                          and g["kind"] == item.get("kind")
                          and str(item.get("res_id", g["res_id"])) == g["res_id"]), None)
            if match is not None:
                matched.add(match)
        if not matched and item.get("kind") != "segment":
            continue
        base = groups[min(matched)] if matched else {}
        unused.difference_update(matched)
        record = {**base, **item}
        if base.get("kind") == "ligand" and item.get("kind") != "segment":
            record["kind"] = "ligand"
        if len(matched) == 1 and item.get("kind") != "segment":
            indices = base["atom_indices"]
        record["atom_indices"] = indices or base.get("atom_indices", ())
        ordered.append(record)

    # Partial sequence payloads can omit whole stretches or all heteroatoms.
    ordered.extend(groups[i] for i in sorted(unused))
    if any(groups[i]["kind"] != "ligand" for i in unused):
        ordered.sort(key=lambda g: next(iter(g["atom_indices"]), float("inf")))
    return ordered


def _residue(item, pos, masks):
    indices = tuple(item["atom_indices"])
    coords = not masks["coordinate"].isdisjoint(indices)
    seq = not masks["sequence"].isdisjoint(indices)
    return ResidueUnit(
        pos, str(item.get("res_id", pos + 1)), str(item.get("ins_code") or ""),
        str(item.get("res_name") or ""), indices, _ROLES[coords, seq],
        hotspot=not masks["hotspot"].isdisjoint(indices),
        unindexed=not masks["index"].isdisjoint(indices),
    )


def _polymer_block(chain, units):
    first, last = units[0], units[-1]
    return ContigBlock(
        "polymer", chain, tuple(i for u in units for i in u.atom_indices),
        start_pos=first.pos, end_pos=last.pos, start_resi=first.display_label,
        end_resi=last.display_label, role=first.role, residue_count=len(units),
        has_hotspot=any(u.hotspot for u in units),
        has_unindexed=any(u.unindexed for u in units),
    )


def _segment_block(chain, items, pos, number, chain_type):
    item = items[pos]
    bounds = re.fullmatch(r"(\d+)-(\d+)", item.get("res_name") or "")
    minimum = int(item.get("minimum", bounds[1] if bounds else 1))
    maximum = int(item.get("maximum", bounds[2] if bounds else minimum))
    before = next((g["atom_indices"][-1] for g in reversed(items[:pos]) if g["atom_indices"]), None)
    after = next((g["atom_indices"][0] for g in items[pos + 1:] if g["atom_indices"]), None)
    return ContigBlock(
        "segment", chain, tuple(item["atom_indices"]), segment_index=number,
        minimum=minimum, maximum=maximum, realized_length=item.get("realized_length"),
        before_anchor_idx=before, after_anchor_idx=after, is_standalone_chain=len(items) == 1,
        chain_type=item.get("chain_type") or chain_type,
    )


def _polymer_track(chain, items, masks, chain_type):
    residues, blocks, run = [], [], []
    number = 0
    for pos, item in enumerate(items):
        unit = None if item["kind"] == "segment" else _residue(item, len(residues), masks)
        if run and (unit is None or unit.role != run[-1].role):
            blocks.append(_polymer_block(chain, run))
            run = []
        if unit is None:
            blocks.append(_segment_block(chain, items, pos, number, chain_type))
            number += 1
        else:
            run.append(unit)
            residues.append(unit)
    if run:
        blocks.append(_polymer_block(chain, run))
    kind = "polymer" if residues else "segment_only"
    unit = "aa" if chain_type.startswith("polypeptide") else "nt"
    summary = f"{len(residues)} {unit}" if residues else "设计链"
    return ChainTrack(chain, kind, tuple(residues), tuple(blocks), len(residues), summary)


def _ligand_track(chain, item, masks):
    indices = tuple(item["atom_indices"])
    ligand = ContigBlock(
        "ligand", chain, indices, res_id=str(item["res_id"]) + str(item.get("ins_code") or ""),
        res_name=item["res_name"], pose_fixed=masks["coordinate"].issuperset(indices),
        seq_fixed=masks["sequence"].issuperset(indices),
    )
    return ChainTrack(chain, "ligand", (), (ligand,), 0, ligand.res_name)


def build_chain_tracks(view: dict, atoms_meta: Sequence[dict], specs: Optional[dict] = None,
                       *, layers=None) -> list[ChainTrack]:
    """Return ordered chain tracks using one revision's masks and server atom offsets."""
    structure = view.get("structure") or {}
    if layers is None:
        data = dict(view, structure=structure)
        data.setdefault("atom_ids", range(len(atoms_meta)))
        layers = layers_for_view(data, specs)
    masks = {k: set() for k in ("coordinate", "sequence", "index", "hotspot")}
    for layer in layers:
        if layer.key in masks:
            masks[layer.key].update(layer.indices)
    chains = _atom_groups(atoms_meta)
    sequences = {str(c.get("chain_id") or ""): c for c in structure.get("sequence") or ()}
    tracks, ligands = [], []
    for chain in dict.fromkeys([*sequences, *chains]):
        seq = sequences.get(chain, {})
        entries = _ordered_items(chains[chain], seq.get("items"))
        items = []
        for entry in entries:
            if entry["kind"] == "ligand":
                ligands.append(_ligand_track(chain, entry, masks))
            else:
                items.append(entry)
        if items:
            tracks.append(_polymer_track(chain, items, masks, seq.get("chain_type") or PROTEIN))
    return tracks + ligands


def _range_units(track, start_pos, end_pos):
    start, end = sorted((int(start_pos), int(end_pos)))
    if start < 0 or end >= len(track.residues):
        raise ValueError("请选择有效的链内残基范围。")
    return track.residues[start:end + 1]


def range_indices(track, start_pos, end_pos):
    """Return the exact server offsets for a range, excluding embedded segments."""
    return [i for u in _range_units(track, start_pos, end_pos) for i in u.atom_indices]


def build_range_role_ops(track, start_pos, end_pos, role, revision, schema_conditions=None):
    """Apply a role to the inclusive 0-based polymer interval."""
    if role not in ROLE_RECIPES:
        raise ValueError("未知残基角色。")
    indices = range_indices(track, start_pos, end_pos)
    ops, _ = build_role_recipe_ops(ROLE_RECIPES[role], indices, "residue", revision, schema_conditions)
    return ops


def build_range_flag_ops(track, start_pos, end_pos, flag_key, enabled, revision, schema_conditions=None):
    """Toggle a flag independently of the coordinate and sequence masks."""
    if flag_key not in ("hotspot", "index"):
        raise ValueError("未知残基标记。")
    if schema_conditions is not None:
        spec = schema_conditions.get(flag_key)
        if not spec or spec.get("visible") is False:
            raise ValueError("当前服务端不支持此标记。")
    return [("conditions", dict(
        atom_indices=range_indices(track, start_pos, end_pos), scope="residue",
        expected_revision=int(revision), condition=flag_key, enabled=bool(enabled), value=None,
    ))]


def _segment_payload(minimum, maximum, chain_type, *, anchor=None, before=True, chain_id=None):
    minimum, maximum = int(minimum), int(maximum)
    if not 1 <= minimum <= maximum:
        raise ValueError("片段长度需满足 1 ≤ 最小值 ≤ 最大值。")
    payload = dict(minimum=minimum, maximum=maximum, new_chain=anchor is None, before=before,
                   chain_type=chain_type)
    if anchor is None:
        payload["chain_id"] = chain_id
    else:
        payload["atom_index"] = anchor
    return "segments", payload


def build_insert_segment_for_range_ops(track, start_pos, end_pos, position, minimum, maximum,
                                       chain_type=PROTEIN):
    """Insert adjacent to the selected interval, or start a separate chain."""
    if position == "new_chain":
        return [_segment_payload(minimum, maximum, chain_type)]
    if position not in ("before", "after"):
        raise ValueError("未知片段插入位置。")
    indices = range_indices(track, start_pos, end_pos)
    before = position == "before"
    anchor = indices[0] if before else indices[-1]
    return [_segment_payload(minimum, maximum, chain_type, anchor=anchor, before=before)]


def build_delete_segment_ops(seg_block):
    """Remove only the placeholder or realized atoms owned by this segment."""
    if seg_block.kind != "segment" or not seg_block.atom_indices:
        raise ValueError("片段缺少原子定位，请重新加载结构。")
    return [("delete", {"atom_indices": sorted(set(seg_block.atom_indices)),
                        "close_residue_gaps": False})]


def build_resize_segment_ops(atoms_meta, seg_block, new_min, new_max, chain_type=PROTEIN):
    """Build a single transaction with anchors in the post-deletion index space."""
    ops = build_delete_segment_ops(seg_block)
    deleted = ops[0][1]["atom_indices"]
    if seg_block.is_standalone_chain:
        insert = _segment_payload(new_min, new_max, chain_type, chain_id=seg_block.chain_id)
    else:
        anchor = seg_block.after_anchor_idx
        before = anchor is not None
        if not before:
            anchor = seg_block.before_anchor_idx
        if anchor is None or not 0 <= anchor < len(atoms_meta):
            raise ValueError("找不到片段的相邻锚点。")
        atom = atoms_meta[anchor]
        if str(atom.get("chain", atom.get("chain_id")) or "") != seg_block.chain_id:
            raise ValueError("片段锚点已变更，请刷新输入。")
        insert = _segment_payload(new_min, new_max, chain_type, before=before,
                                  anchor=remap_index_after_delete(anchor, deleted))
    return [*ops, insert]


def build_pymol_selection_expr(track, start_pos, end_pos, atom_ids=None):
    """Use compact resi notation only when it uniquely describes the selected run."""
    units = _range_units(track, start_pos, end_pos)
    labels = [u.display_label for u in units]
    chain = track.chain_id
    safe_chain = bool(re.fullmatch(r"[A-Za-z0-9_]+", chain))
    selected = set(labels)
    unique = sum(u.display_label in selected for u in track.residues) == len(selected)
    sequential = all(label.isdecimal() and int(label) == int(labels[0]) + i
                     for i, label in enumerate(labels))
    if safe_chain and unique and sequential:
        span = labels[0] if len(labels) == 1 else f"{labels[0]}-{labels[-1]}"
        return f"chain {chain} and resi {span}"
    if atom_ids is not None:
        ids = [str(int(atom_ids[i])) for u in units for i in u.atom_indices]
        return "id " + "+".join(ids)
    if not unique or (chain and not safe_chain) or not all(re.fullmatch(r"-?\d+[A-Za-z]?", v) for v in labels):
        raise ValueError("此范围需要原子 ID 才能精确选择。")
    expression = "+".join(label.replace("-", "\\-") for label in labels)
    chain = chain or '""'
    return f"chain {chain} and resi {expression}"
