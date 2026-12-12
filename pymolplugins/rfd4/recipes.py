"""Pure-Python guided design workflow builders ported from AtomWorks Studio Web.

All builders produce standard ``(operation, payload)`` sequences executable through
``ApiClient.edit_batch`` (Protocol 2 single round-trip or Protocol 1 sequential
fallback), keeping business logic decoupled from Qt and PyMOL.
"""

from __future__ import annotations

from bisect import bisect_left
import re
from typing import Any, Iterable, Optional, Sequence

_SEGMENT_RESNAME_RE = re.compile(r"^(\d+)-(\d+)$")
_WATER_RESNAMES = frozenset({"HOH", "WAT", "DOD", "H2O"})
_BACKBONE_ATOMS = frozenset({"N", "CA", "C", "O", "OXT"})
_POLYMER_RESNAMES = frozenset({
    "ALA", "ARG", "ASN", "ASP", "CYS", "GLN", "GLU", "GLY", "HIS", "ILE",
    "LEU", "LYS", "MET", "PHE", "PRO", "SER", "THR", "TRP", "TYR", "VAL",
    "MSE", "SEC", "PYL", "UNK",
    "DA", "DC", "DG", "DT", "DI", "A", "C", "G", "U", "I",
})

ROLE_RECIPES: dict[str, dict[str, Any]] = {
    "hold_fixed": {
        "label": "固定全部",
        "tooltip": "同时固定坐标、序列与索引（Hold Fixed）",
        "steps": (
            ("coordinate", True, None),
            ("sequence", True, None),
            ("index", False, None),
        ),
    },
    "backbone_only": {
        "label": "仅固定骨架",
        "tooltip": "固定坐标但释放序列，用于固定骨架逆折叠设计",
        "steps": (
            ("coordinate", True, None),
            ("sequence", False, None),
        ),
    },
    "redesign": {
        "label": "完全重设计",
        "tooltip": "释放坐标与序列约束，允许模型自由重设计",
        "steps": (
            ("coordinate", False, None),
            ("sequence", False, None),
        ),
    },
    "keep_sequence": {
        "label": "仅固定序列",
        "tooltip": "保留序列但释放坐标，用于重折叠或柔性重排",
        "steps": (
            ("sequence", True, None),
            ("coordinate", False, None),
        ),
    },
}

CATH_QUICK_PRESETS: tuple[tuple[str, str], ...] = (
    ("1.10", "1.10 正交α束"),
    ("1.20.120", "1.20.120 四螺旋束"),
    ("1.25.40", "1.25.40 TPR重复"),
    ("2.40.128", "2.40.128 β桶"),
    ("2.60.40", "2.60.40 Ig三明治"),
    ("3.20.20", "3.20.20 TIM桶"),
    ("3.30.70", "3.30.70 铁氧还蛋白"),
    ("3.40.50", "3.40.50 Rossmann"),
    ("x.x.x.x", "清除折叠"),
)


def remap_index_after_delete(index: int, sorted_deleted: Sequence[int]) -> int:
    """Return the new 0-based atom index after removing ``sorted_deleted``."""
    pos = bisect_left(sorted_deleted, index)
    if pos < len(sorted_deleted) and sorted_deleted[pos] == index:
        raise ValueError(f"Atom index {index} was deleted and cannot be remapped.")
    return index - pos


def _segment_mean_length(res_name: str) -> int:
    match = _SEGMENT_RESNAME_RE.match(str(res_name or "").strip())
    if not match:
        return 1
    lo, hi = int(match.group(1)), int(match.group(2))
    return max(1, round((lo + hi) / 2))


def is_segment_atom(atom: dict[str, Any]) -> bool:
    if atom.get("is_segment"):
        return True
    return bool(_SEGMENT_RESNAME_RE.match(str(atom.get("res_name") or "").strip()))


def is_water_atom(atom: dict[str, Any]) -> bool:
    return str(atom.get("res_name") or "").strip().upper() in _WATER_RESNAMES


def is_polymer_atom(atom: dict[str, Any]) -> bool:
    if is_segment_atom(atom) or is_water_atom(atom):
        return False
    if "is_polymer" in atom and atom["is_polymer"] is not None:
        return bool(atom["is_polymer"])
    return str(atom.get("res_name") or "").strip().upper() in _POLYMER_RESNAMES


def _residue_key(atom: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(atom.get("chain") or ""),
        str(atom.get("res_id") or ""),
        str(atom.get("ins_code") or ""),
    )


def _chain_residues(
    atoms_meta: Sequence[dict[str, Any]],
    chain: str,
    *,
    include_segments: bool = False,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for atom in atoms_meta:
        if str(atom.get("chain") or "") != chain:
            continue
        idx = int(atom["index"])
        if is_segment_atom(atom):
            if include_segments:
                out.append({
                    "key": ("__seg__", str(idx), ""),
                    "segment": True,
                    "atoms": [idx],
                    "length": _segment_mean_length(atom.get("res_name", "")),
                })
            continue
        if not is_polymer_atom(atom):
            continue
        key = _residue_key(atom)
        if not out or out[-1]["key"] != key:
            out.append({"key": key, "segment": False, "atoms": [], "length": 1})
        out[-1]["atoms"].append(idx)
    return out


def extract_atoms_meta_from_pymol(
    obj_name: str,
    atom_ids: Sequence[int],
    placeholder_ids: Optional[Iterable[int]] = None,
) -> list[dict[str, Any]]:
    """Extract ordered server-indexed atom metadata from a PyMOL object."""
    from pymol import cmd

    placeholders = set(placeholder_ids or ())
    model = cmd.get_model(f"model {obj_name}")
    by_id = {int(atom.id): atom for atom in model.atom}
    meta: list[dict[str, Any]] = []
    for server_idx, pymol_id in enumerate(atom_ids):
        atom = by_id.get(int(pymol_id))
        if atom is None:
            meta.append({
                "index": server_idx,
                "chain": "",
                "res_id": "",
                "ins_code": "",
                "res_name": "",
                "atom_name": "",
                "is_polymer": False,
                "is_segment": int(pymol_id) in placeholders,
            })
            continue
        resn = str(getattr(atom, "resn", "") or "").strip()
        is_seg = int(pymol_id) in placeholders or bool(_SEGMENT_RESNAME_RE.match(resn))
        is_water = resn.upper() in _WATER_RESNAMES
        het = bool(getattr(atom, "hetatm", False))
        is_poly = (not is_seg) and (not is_water) and (
            (not het) or (resn.upper() in _POLYMER_RESNAMES)
        )
        resi_raw = str(getattr(atom, "resi", "") or "").strip()
        ins_code = ""
        res_id = resi_raw
        if resi_raw and resi_raw[-1].isalpha():
            ins_code = resi_raw[-1]
            res_id = resi_raw[:-1]
        meta.append({
            "index": server_idx,
            "chain": str(getattr(atom, "chain", "") or ""),
            "res_id": res_id,
            "ins_code": ins_code,
            "res_name": resn,
            "atom_name": str(getattr(atom, "name", "") or "").strip(),
            "is_polymer": is_poly,
            "is_segment": is_seg,
        })
    return meta


def build_role_recipe_ops(
    recipe_id: str,
    atom_indices: Sequence[int],
    scope: str,
    revision: int,
    schema_conditions: Optional[dict[str, Any]] = None,
) -> tuple[list[tuple[str, dict[str, Any]]], str]:
    """Build compound condition edits for a quick role recipe (Hold Fixed, Redesign, etc.)."""
    recipe = ROLE_RECIPES.get(recipe_id)
    if not recipe:
        raise ValueError(f"不支持的快捷方案：{recipe_id}")
    unique_indices = list(dict.fromkeys(int(i) for i in atom_indices))
    if not unique_indices:
        raise ValueError("请先在 PyMOL 中选择至少一个原子或残基。")
    if scope not in ("atom", "residue", "chain"):
        raise ValueError("选择范围必须是原子、残基或链。")

    ops: list[tuple[str, dict[str, Any]]] = []
    for cond_key, enabled, value in recipe["steps"]:
        if schema_conditions is not None:
            spec = schema_conditions.get(cond_key)
            if not spec or spec.get("visible") is False:
                continue
        ops.append((
            "conditions",
            {
                "atom_indices": unique_indices,
                "scope": scope,
                "expected_revision": int(revision),
                "condition": cond_key,
                "enabled": bool(enabled),
                "value": value,
            },
        ))
    if not ops:
        raise ValueError(f"当前服务端不支持「{recipe['label']}」所需的条件。")
    return ops, f"已应用「{recipe['label']}」（{len(ops)} 项条件）"


def build_motif_scaffold_ops(
    atoms_meta: Sequence[dict[str, Any]],
    selected_indices: Sequence[int],
    revision: int,
    *,
    spread: float = 0.25,
    sidechains_only: bool = False,
    unindexed: bool = False,
    total_min: Optional[int] = None,
    total_max: Optional[int] = None,
) -> tuple[list[tuple[str, dict[str, Any]]], str]:
    """Keep selected motif residues, drop surrounding polymer, and insert gap expandable segments.

    Mirrors ``StudioDoc.scaffoldMotif`` from web.rfd4-proteina.org.
    """
    n_atoms = len(atoms_meta)
    valid_sel = sorted({int(i) for i in selected_indices if 0 <= int(i) < n_atoms})
    if not valid_sel:
        raise ValueError("请先选择要保留的 Motif 残基。")

    selected_res_keys = {_residue_key(atoms_meta[i]) for i in valid_sel}
    keep_all = [
        int(a["index"])
        for a in atoms_meta
        if (not is_segment_atom(a)) and _residue_key(a) in selected_res_keys
    ]
    keep_polymer = [i for i in keep_all if is_polymer_atom(atoms_meta[i])]
    if not keep_polymer:
        raise ValueError("请至少选择一个蛋白或核酸残基作为 Motif。")

    kept_keys = {_residue_key(atoms_meta[i]) for i in keep_polymer}
    chains = list(dict.fromkeys(str(atoms_meta[i].get("chain") or "") for i in keep_polymer))
    spread_val = max(0.0, min(0.95, float(spread)))

    def _range(length: int) -> tuple[int, int]:
        lo = max(1, round(length * (1.0 - spread_val)))
        hi = max(lo, round(length * (1.0 + spread_val)))
        return lo, hi

    drop_set: set[int] = set()
    # Each gap: (orig_anchor_index, before, min_len, max_len)
    gaps: list[tuple[int, bool, int, int]] = []

    for chain in chains:
        residues = _chain_residues(atoms_meta, chain, include_segments=True)
        for res in residues:
            if res["key"] not in kept_keys:
                drop_set.update(res["atoms"])
        first_kept = next((r for r in residues if r["key"] in kept_keys), None)
        if first_kept is None:
            continue
        if unindexed:
            non_motif_len = sum(
                res["length"] for res in residues if res["key"] not in kept_keys
            )
            default_lo, default_hi = _range(max(1, non_motif_len))
            lo = max(1, round(total_min)) if total_min is not None else default_lo
            hi = max(lo, round(total_max)) if total_max is not None else max(lo, default_hi)
            gaps.append((first_kept["atoms"][0], True, lo, hi))
            continue

        run_len = 0
        last_kept: Optional[dict[str, Any]] = None

        def _flush(next_kept: Optional[dict[str, Any]]) -> None:
            nonlocal run_len
            if run_len <= 0:
                return
            anchor_res = last_kept if last_kept is not None else next_kept
            if anchor_res is not None:
                before = last_kept is None
                anchor_idx = anchor_res["atoms"][0] if before else anchor_res["atoms"][-1]
                lo, hi = _range(run_len)
                gaps.append((anchor_idx, before, lo, hi))
            run_len = 0

        for res in residues:
            if res["key"] in kept_keys:
                _flush(res)
                last_kept = res
            else:
                run_len += res["length"]
        _flush(None)

    crd_atoms = (
        [
            i
            for i in keep_all
            if (not is_polymer_atom(atoms_meta[i]))
            or str(atoms_meta[i].get("atom_name") or "").upper() not in _BACKBONE_ATOMS
        ]
        if sidechains_only
        else list(keep_all)
    )

    ops: list[tuple[str, dict[str, Any]]] = []
    if sidechains_only:
        ops.append((
            "conditions",
            {
                "atom_indices": keep_all,
                "scope": "atom",
                "expected_revision": int(revision),
                "condition": "coordinate",
                "enabled": False,
                "value": None,
            },
        ))
    if crd_atoms:
        ops.append((
            "conditions",
            {
                "atom_indices": crd_atoms,
                "scope": "atom",
                "expected_revision": int(revision),
                "condition": "coordinate",
                "enabled": True,
                "value": None,
            },
        ))
    ops.append((
        "conditions",
        {
            "atom_indices": keep_all,
            "scope": "atom",
            "expected_revision": int(revision),
            "condition": "sequence",
            "enabled": True,
            "value": None,
        },
    ))
    ops.append((
        "conditions",
        {
            "atom_indices": keep_polymer,
            "scope": "atom",
            "expected_revision": int(revision),
            "condition": "index",
            "enabled": bool(unindexed),
            "value": None,
        },
    ))

    drop_sorted = sorted(drop_set)
    if drop_sorted:
        ops.append((
            "delete",
            {
                "atom_indices": drop_sorted,
                "close_residue_gaps": False,
            },
        ))

    remapped_gaps = [
        (remap_index_after_delete(anchor, drop_sorted), before, lo, hi)
        for anchor, before, lo, hi in gaps
    ]
    # Insert from highest atom index down (C-term -> N-term); when sharing an anchor
    # (single-residue motif with N and C gaps), insert after (before=False) first so
    # before=True still targets the exact anchor index.
    remapped_gaps.sort(key=lambda item: (-item[0], 1 if item[1] else 0))
    for anchor_idx, before, lo, hi in remapped_gaps:
        ops.append((
            "segments",
            {
                "minimum": int(lo),
                "maximum": int(hi),
                "new_chain": False,
                "before": bool(before),
                "atom_index": int(anchor_idx),
            },
        ))

    mode_text = "无索引 Motif" if unindexed else "有索引 Motif"
    msg = f"已构建{mode_text}支架：保留 {len(kept_keys)} 个 Motif 残基，插入 {len(remapped_gaps)} 段可变片段。"
    return ops, msg


def build_replace_with_segment_ops(
    atoms_meta: Sequence[dict[str, Any]],
    selected_indices: Sequence[int],
    minimum: int,
    maximum: int,
    *,
    chain_type: Optional[str] = None,
) -> tuple[list[tuple[str, dict[str, Any]]], str]:
    """Replace each contiguous run of selected polymer residues with a min-max expandable segment.

    Mirrors ``StudioDoc.replaceWithSegments`` from web.rfd4-proteina.org.
    """
    min_len = int(minimum)
    max_len = int(maximum)
    if min_len < 1 or max_len < min_len:
        raise ValueError("最大残基数不能小于最小残基数，且最小残基数至少为 1。")

    n_atoms = len(atoms_meta)
    valid_sel = sorted({int(i) for i in selected_indices if 0 <= int(i) < n_atoms})
    if not valid_sel:
        raise ValueError("请先选择要替换为可变片段的聚合物残基。")

    selected_keys = {
        _residue_key(atoms_meta[i])
        for i in valid_sel
        if is_polymer_atom(atoms_meta[i])
    }
    if not selected_keys:
        raise ValueError("所选原子不包含可替换的蛋白或核酸残基。")

    chains = list(dict.fromkeys(
        str(atoms_meta[i].get("chain") or "")
        for i in valid_sel
        if is_polymer_atom(atoms_meta[i])
    ))

    drop_set: set[int] = set()
    anchored_gaps: list[tuple[int, bool]] = []
    new_chain_gaps: list[Optional[str]] = []

    for chain in chains:
        # Existing placeholders break runs and can be the closest surviving anchor.
        residues = _chain_residues(atoms_meta, chain, include_segments=True)
        in_run = False
        for pos, res in enumerate(residues):
            if res["key"] not in selected_keys:
                in_run = False
                continue
            drop_set.update(res["atoms"])
            if in_run:
                continue
            in_run = True
            prev_res = next(
                (r for r in reversed(residues[:pos]) if r["key"] not in selected_keys),
                None,
            )
            next_res = next(
                (r for r in residues[pos + 1:] if r["key"] not in selected_keys),
                None,
            )
            if prev_res is not None:
                anchored_gaps.append((prev_res["atoms"][-1], False))
            elif next_res is not None:
                anchored_gaps.append((next_res["atoms"][0], True))
            else:
                new_chain_gaps.append(chain if 1 <= len(chain) <= 4 else None)

    drop_sorted = sorted(drop_set)
    if not drop_sorted:
        raise ValueError("没有找到可替换的残基。")

    ops: list[tuple[str, dict[str, Any]]] = [
        (
            "delete",
            {
                "atom_indices": drop_sorted,
                "close_residue_gaps": False,
            },
        )
    ]

    remapped = [
        (remap_index_after_delete(anchor, drop_sorted), before)
        for anchor, before in anchored_gaps
    ]
    remapped.sort(key=lambda item: (-item[0], 1 if item[1] else 0))
    for anchor_idx, before in remapped:
        ops.append((
            "segments",
            {
                "minimum": min_len,
                "maximum": max_len,
                "new_chain": False,
                "before": bool(before),
                "atom_index": int(anchor_idx),
                **({"chain_type": chain_type} if chain_type else {}),
            },
        ))
    for chain_id in new_chain_gaps:
        ops.append((
            "segments",
            {
                "minimum": min_len,
                "maximum": max_len,
                "new_chain": True,
                "before": True,
                "chain_id": chain_id,
                "chain_type": chain_type or "polypeptide(L)",
            },
        ))

    seg_count = len(remapped) + len(new_chain_gaps)
    msg = f"已将 {len(selected_keys)} 个残基替换为 {seg_count} 段 {min_len}–{max_len} 可变片段。"
    return ops, msg


def build_ligand_binder_ops(
    atoms_meta: Sequence[dict[str, Any]],
    revision: int,
    *,
    remove_protein: bool = True,
    pose_fixed: bool = True,
    minimum: int = 100,
    maximum: int = 150,
    chain_type: str = "polypeptide(L)",
) -> tuple[list[tuple[str, dict[str, Any]]], str]:
    """Set up a de novo binder chain around all non-water ligand atoms.

    Mirrors ``StudioDoc.designAroundLigand`` from web.rfd4-proteina.org.
    """
    min_len = int(minimum)
    max_len = int(maximum)
    if min_len < 1 or max_len < min_len:
        raise ValueError("最大残基数不能小于最小残基数，且最小残基数至少为 1。")

    ligand_atoms: list[int] = []
    polymer_atoms: list[int] = []
    ligand_names: set[str] = set()
    for atom in atoms_meta:
        idx = int(atom["index"])
        if is_water_atom(atom):
            continue
        if is_polymer_atom(atom) or is_segment_atom(atom):
            polymer_atoms.append(idx)
        else:
            ligand_atoms.append(idx)
            name = str(atom.get("res_name") or "").strip()
            if name:
                ligand_names.add(name)

    if not ligand_atoms:
        raise ValueError("当前结构中未检测到非水配体（HETATM）原子。")

    ops: list[tuple[str, dict[str, Any]]] = []
    drop_sorted: list[int] = []
    if remove_protein and polymer_atoms:
        drop_sorted = sorted(polymer_atoms)
        ops.append((
            "delete",
            {
                "atom_indices": drop_sorted,
                "close_residue_gaps": False,
            },
        ))

    surviving_ligands = [
        remap_index_after_delete(i, drop_sorted) for i in ligand_atoms
    ]
    ops.append((
        "conditions",
        {
            "atom_indices": surviving_ligands,
            "scope": "atom",
            "expected_revision": int(revision),
            "condition": "sequence",
            "enabled": True,
            "value": None,
        },
    ))
    ops.append((
        "conditions",
        {
            "atom_indices": surviving_ligands,
            "scope": "atom",
            "expected_revision": int(revision),
            "condition": "coordinate",
            "enabled": bool(pose_fixed),
            "value": None,
        },
    ))
    ops.append((
        "segments",
        {
            "minimum": min_len,
            "maximum": max_len,
            "new_chain": True,
            "before": True,
            "chain_id": None,
            "chain_type": chain_type,
        },
    ))

    lig_desc = ", ".join(sorted(ligand_names)) or f"{len(surviving_ligands)} 个配体原子"
    pose_desc = "固定姿态" if pose_fixed else "自由姿态"
    msg = f"已围绕配体（{lig_desc} · {pose_desc}）设置 {min_len}–{max_len} 残基从头结合蛋白。"
    return ops, msg
