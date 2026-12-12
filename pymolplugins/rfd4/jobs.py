"""Pure-Python multi-GPU / multi-endpoint parallel Job & Batch Manager for RFD4."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
import hashlib
import json
import math
import threading
import time
from typing import Any, Callable, Iterable, Optional
from urllib.parse import urlsplit
import uuid

from .client import ApiClient, ApiError, _normalize_url, redact_secrets
from .store import (
    _sanitize_generation_options,
    extract_condition_snapshot,
    sanitize_error_text,
    sanitize_lineage,
    sanitize_progress,
    sanitize_warnings,
)

_SEED_MODULUS = 2**32
_HEX_CHARS = frozenset("0123456789abcdef")
_MAX_ERROR_LENGTH = 240
_ACTIVE_SHARD_STATUSES = frozenset({"pending", "queued", "running"})
_TERMINAL_STATUSES = frozenset({"complete", "failed", "cancelled", "stale"})
_TERMINAL_SHARD_STATUSES = _TERMINAL_STATUSES
_DEFINITE_REJECT_STATUSES = frozenset({400, 401, 403, 404, 409, 422, 429})
_MAX_EMPTY_COMPLETE_POLLS = 5
_MAX_CANCEL_REPOST_ATTEMPTS = 2
_WAITING_FOR_DESIGNS_WARNING = "服务端已标记完成，正在等待候选结构就绪…"
_COORD_TOLERANCE = 1e-3
_VECTOR_KEYS = frozenset({
    "target", "coord", "coords", "xyz", "position", "positions", "vector", "vec", "center", "centroid",
})
_INDEX_SET_KEYS = frozenset({
    "atom_indices", "indices", "members", "atoms", "hotspots", "residue_indices",
})


def _normalize_server_status(raw_status: Any) -> str:
    s = str(raw_status or "").strip().lower()
    if s in ("cancelled", "canceled"):
        return "cancelled"
    if s in ("complete", "completed"):
        return "complete"
    if s in ("failed", "error"):
        return "failed"
    return s


def _is_cancel_confirmed(resp: Any) -> bool:
    """Return True strictly when ``resp`` is a dict explicitly confirming cancellation."""
    if not isinstance(resp, dict):
        return False
    norm_status = _normalize_server_status(resp.get("status"))
    if norm_status == "cancelled":
        return True
    if norm_status in ("complete", "failed", "stale", "running", "queued", "pending"):
        return False
    return (
        resp.get("cancelled") is True
        or resp.get("canceled") is True
        or resp.get("cancel_confirmed") is True
    )


def _api_extra_tokens(api: Any) -> tuple[str, ...]:
    if api is None:
        return ()
    tok = getattr(api, "token", "")
    if isinstance(tok, str) and tok.strip():
        return (tok.strip(),)
    return ()


def _sanitize_error(
    message: Any,
    max_len: int = _MAX_ERROR_LENGTH,
    extra_tokens: Iterable[str] = (),
) -> str:
    """Strip secrets, redact credentials/tokens, and cap error strings stored on shards or events."""
    if message is None or message == "":
        return ""
    text = sanitize_error_text(message, max_len=0, extra_tokens=extra_tokens)
    text = redact_secrets(text, extra_tokens=extra_tokens)
    text = " ".join(text.split())
    if max_len > 0 and len(text) > max_len:
        text = text[: max(0, max_len - 1)].rstrip() + "…"
    return text


def _call_cancel(api: Any, job_id: str) -> Any:
    cancel_fn = getattr(api, "cancel_job", None)
    if callable(cancel_fn):
        return cancel_fn(job_id)
    return api.cancel(job_id)


def _shard_needs_designs(shard: JobShard) -> bool:
    return shard.status == "complete" and (bool(shard.missing_indices()) or bool(shard.persist_failed))


def _shard_is_active(shard: JobShard) -> bool:
    return (
        shard.status in _ACTIVE_SHARD_STATUSES
        or bool(shard.submitting)
        or _shard_needs_designs(shard)
    )


def _shard_is_pollable(shard: JobShard) -> bool:
    if shard.status in ("queued", "running"):
        return True
    if shard.status == "pending" and shard.recovered_pending and not shard.submitting:
        return True
    if _shard_needs_designs(shard):
        return True
    return False


def _parse_incoming_designs(raw_designs: Any) -> tuple[dict[int, str], int]:
    """Parse positional list or explicit indexed dicts into ({candidate_index: cif}, min_span)."""
    parsed: dict[int, str] = {}
    span = 0
    if isinstance(raw_designs, list):
        span = len(raw_designs)
        for pos, item in enumerate(raw_designs):
            if isinstance(item, str) and item.strip():
                parsed[pos] = item
            elif isinstance(item, dict):
                raw_idx = item.get("candidate_index")
                if raw_idx is None:
                    raw_idx = item.get("index")
                if isinstance(raw_idx, int) and not isinstance(raw_idx, bool) and raw_idx >= 0:
                    idx = raw_idx
                else:
                    idx = pos
                if idx + 1 > span:
                    span = idx + 1
                cif = item.get("cif")
                if isinstance(cif, str) and cif.strip():
                    parsed[idx] = cif
    elif isinstance(raw_designs, dict):
        if "cif" in raw_designs and ("candidate_index" in raw_designs or "index" in raw_designs):
            raw_idx = raw_designs.get("candidate_index", raw_designs.get("index"))
            if isinstance(raw_idx, int) and not isinstance(raw_idx, bool) and raw_idx >= 0:
                span = raw_idx + 1
                cif = raw_designs.get("cif")
                if isinstance(cif, str) and cif.strip():
                    parsed[raw_idx] = cif
        else:
            for k, v in raw_designs.items():
                try:
                    idx = int(k)
                except (TypeError, ValueError):
                    continue
                if idx < 0:
                    continue
                if idx + 1 > span:
                    span = idx + 1
                if isinstance(v, str) and v.strip():
                    parsed[idx] = v
                elif isinstance(v, dict) and isinstance(v.get("cif"), str) and v["cif"].strip():
                    parsed[idx] = v["cif"]
    return parsed, span


def _extract_view_structure_summary(view: dict[str, Any]) -> tuple[int, list[str], list[Any]]:
    structure = view.get("structure") if isinstance(view.get("structure"), dict) else {}
    raw_atom_ids = view.get("atom_ids")
    atom_ids = list(raw_atom_ids) if isinstance(raw_atom_ids, (list, tuple)) else []
    raw_atom_count = structure.get("atom_count")
    if isinstance(raw_atom_count, int) and not isinstance(raw_atom_count, bool):
        atom_count = raw_atom_count
    else:
        atom_count = len(atom_ids)
    raw_chains = structure.get("chain_ids")
    if not isinstance(raw_chains, (list, tuple)):
        raw_chains = view.get("chain_ids")
    chain_ids = [str(c) for c in raw_chains] if isinstance(raw_chains, (list, tuple)) else []
    return atom_count, chain_ids, atom_ids


def _tokenize_cif_line(line: str) -> list[str]:
    """Tokenize a single mmCIF data line, handling quoted strings and '#' comments."""
    tokens: list[str] = []
    n = len(line)
    i = 0
    while i < n:
        while i < n and line[i] in (" ", "\t", "\r"):
            i += 1
        if i >= n or line[i] == "#":
            break
        ch = line[i]
        if ch in ("'", '"'):
            quote = ch
            i += 1
            start = i
            while i < n:
                if line[i] == quote and (i + 1 >= n or line[i + 1] in (" ", "\t", "\r")):
                    break
                i += 1
            tokens.append(line[start:i])
            if i < n and line[i] == quote:
                i += 1
        else:
            start = i
            while i < n and line[i] not in (" ", "\t", "\r"):
                i += 1
            tokens.append(line[start:i])
    return tokens


def _canonical_cif_atoms(
    cif_text: str,
) -> list[tuple[str, str, str, str, str, float, float, float]]:
    """Parse canonical mmCIF _atom_site records: (chain, resn, resi, atom_name, elem, x, y, z)."""
    if not isinstance(cif_text, str) or not cif_text.strip():
        return []
    lines = cif_text.splitlines()
    atoms: list[tuple[str, str, str, str, str, float, float, float]] = []
    i = 0
    n_lines = len(lines)
    in_semicolon = False
    while i < n_lines:
        raw = lines[i]
        stripped = raw.strip()
        if in_semicolon:
            if raw.startswith(";"):
                in_semicolon = False
            i += 1
            continue
        if raw.startswith(";"):
            in_semicolon = True
            i += 1
            continue
        if stripped.lower() == "loop_":
            i += 1
            cols: list[str] = []
            while i < n_lines:
                c_line = lines[i].strip()
                if not c_line or c_line.startswith("#"):
                    i += 1
                    continue
                if c_line.startswith("_"):
                    cols.append(c_line.split()[0])
                    i += 1
                else:
                    break
            if not cols or not any(c.startswith("_atom_site.") for c in cols):
                continue
            col_map = {name.lower(): idx for idx, name in enumerate(cols)}
            x_idx = col_map.get("_atom_site.cartn_x")
            y_idx = col_map.get("_atom_site.cartn_y")
            z_idx = col_map.get("_atom_site.cartn_z")
            if x_idx is None or y_idx is None or z_idx is None:
                continue
            auth_chain_idx = col_map.get("_atom_site.auth_asym_id")
            label_chain_idx = col_map.get("_atom_site.label_asym_id")
            label_comp_idx = col_map.get("_atom_site.label_comp_id")
            auth_comp_idx = col_map.get("_atom_site.auth_comp_id")
            auth_seq_idx = col_map.get("_atom_site.auth_seq_id")
            label_seq_idx = col_map.get("_atom_site.label_seq_id")
            label_atom_idx = col_map.get("_atom_site.label_atom_id")
            auth_atom_idx = col_map.get("_atom_site.auth_atom_id")
            elem_idx = col_map.get("_atom_site.type_symbol")
            ncols = len(cols)
            row_tokens: list[str] = []

            def _pick(row: list[str], primary: Optional[int], fallback: Optional[int]) -> str:
                if primary is not None and primary < len(row):
                    val = row[primary]
                    if val not in (".", "?", ""):
                        return val
                if fallback is not None and fallback < len(row):
                    val = row[fallback]
                    if val not in (".", "?", ""):
                        return val
                return ""

            while i < n_lines:
                d_raw = lines[i]
                d_strip = d_raw.strip()
                if not d_strip or d_strip.startswith("#"):
                    if row_tokens:
                        break
                    i += 1
                    continue
                lower = d_strip.lower()
                if (
                    d_strip.startswith("_")
                    or d_raw.startswith(";")
                    or lower == "loop_"
                    or lower.startswith("data_")
                    or lower.startswith("save_")
                ):
                    break
                row_tokens.extend(_tokenize_cif_line(d_raw))
                while len(row_tokens) >= ncols:
                    row = row_tokens[:ncols]
                    row_tokens = row_tokens[ncols:]
                    try:
                        x = float(row[x_idx])
                        y = float(row[y_idx])
                        z = float(row[z_idx])
                    except (ValueError, TypeError):
                        raise ValueError("mmCIF _atom_site 包含非法坐标值")
                    if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
                        raise ValueError("mmCIF _atom_site 包含非有限坐标值")
                    chain = _pick(row, auth_chain_idx, label_chain_idx)
                    resn = _pick(row, label_comp_idx, auth_comp_idx)
                    resi = _pick(row, auth_seq_idx, label_seq_idx)
                    atom_name = _pick(row, label_atom_idx, auth_atom_idx)
                    elem = _pick(row, elem_idx, None).upper()
                    atoms.append((chain, resn, resi, atom_name, elem, x, y, z))
                i += 1
            continue
        i += 1
    return atoms


def _extract_view_atoms(
    view: dict[str, Any],
) -> Optional[list[tuple[str, str, str, str, str, float, float, float]]]:
    """Extract canonical atom geometry records from a view's ``atoms`` / ``coords`` fields, if present."""
    structure = view.get("structure") if isinstance(view.get("structure"), dict) else {}
    raw_atoms = view.get("atoms")
    if raw_atoms is None:
        raw_atoms = structure.get("atoms")
    if isinstance(raw_atoms, (list, tuple)) and raw_atoms:
        parsed: list[tuple[str, str, str, str, str, float, float, float]] = []
        for item in raw_atoms:
            if isinstance(item, dict):
                vec = item.get("coords")
                if vec is None:
                    vec = item.get("xyz")
                if vec is None:
                    vec = item.get("position")
                if isinstance(vec, (list, tuple)) and len(vec) == 3:
                    raw_x, raw_y, raw_z = vec[0], vec[1], vec[2]
                else:
                    raw_x = item.get("x", item.get("Cartn_x"))
                    raw_y = item.get("y", item.get("Cartn_y"))
                    raw_z = item.get("z", item.get("Cartn_z"))
                if raw_x is None or raw_y is None or raw_z is None:
                    return None
                try:
                    x, y, z = float(raw_x), float(raw_y), float(raw_z)
                except (TypeError, ValueError):
                    return None
                if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
                    return None
                chain = str(item.get("chain") or item.get("chain_id") or item.get("asym_id") or "")
                resn = str(item.get("resn") or item.get("comp_id") or item.get("residue_name") or "")
                resi_val = item.get("resi", item.get("seq_id", item.get("residue_index", "")))
                resi = "" if resi_val is None else str(resi_val)
                atom_name = str(item.get("name") or item.get("atom_name") or item.get("label_atom_id") or "")
                elem = str(item.get("elem") or item.get("element") or item.get("type_symbol") or "").upper()
                parsed.append((chain, resn, resi, atom_name, elem, x, y, z))
            elif isinstance(item, (list, tuple)) and len(item) == 3:
                try:
                    x, y, z = float(item[0]), float(item[1]), float(item[2])
                except (TypeError, ValueError):
                    return None
                if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
                    return None
                parsed.append(("", "", "", "", "", x, y, z))
            else:
                return None
        return parsed

    raw_coords = view.get("coords")
    if raw_coords is None:
        raw_coords = view.get("positions")
    if raw_coords is None:
        raw_coords = structure.get("coords")
    if raw_coords is None:
        raw_coords = structure.get("positions")
    raw_elems = view.get("elements")
    if raw_elems is None:
        raw_elems = structure.get("elements")
    if isinstance(raw_coords, (list, tuple)) and raw_coords:
        parsed_c: list[tuple[str, str, str, str, str, float, float, float]] = []
        for idx, pt in enumerate(raw_coords):
            if not isinstance(pt, (list, tuple)) or len(pt) != 3:
                return None
            try:
                x, y, z = float(pt[0]), float(pt[1]), float(pt[2])
            except (TypeError, ValueError):
                return None
            if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
                return None
            elem = (
                str(raw_elems[idx]).upper()
                if isinstance(raw_elems, (list, tuple)) and idx < len(raw_elems)
                else ""
            )
            parsed_c.append(("", "", "", "", elem, x, y, z))
        return parsed_c
    return None


def _compare_atom_records(
    exp_atoms: list[tuple[str, str, str, str, str, float, float, float]],
    rep_atoms: list[tuple[str, str, str, str, str, float, float, float]],
    tol: float = _COORD_TOLERANCE,
) -> Optional[str]:
    if len(exp_atoms) != len(rep_atoms):
        return "解析原子数不一致 (%d != %d)" % (len(exp_atoms), len(rep_atoms))
    for idx, (a, b) in enumerate(zip(exp_atoms, rep_atoms)):
        if a[:5] != b[:5]:
            return "第 %d 个原子身份/元素不一致 (%s != %s)" % (idx, a[:5], b[:5])
        if (
            abs(a[5] - b[5]) > tol
            or abs(a[6] - b[6]) > tol
            or abs(a[7] - b[7]) > tol
        ):
            return "第 %d 个原子坐标不一致 ((%.3f, %.3f, %.3f) != (%.3f, %.3f, %.3f))" % (
                idx,
                a[5],
                a[6],
                a[7],
                b[5],
                b[6],
                b[7],
            )
    return None


def _verify_replicated_cif_equivalence(
    expected_cif: str,
    replicated_cif: Any,
    ep_url: str,
) -> None:
    """Compare canonical atom geometry between source CIF and replicated secondary CIF."""
    exp_atoms = _canonical_cif_atoms(expected_cif)
    if not exp_atoms:
        return
    if not isinstance(replicated_cif, str) or not replicated_cif.strip():
        raise ValueError("副节点 %s 复制会话与主节点坐标/几何不一致：副节点未返回有效 CIF" % ep_url)
    rep_atoms = _canonical_cif_atoms(replicated_cif)
    diff = _compare_atom_records(exp_atoms, rep_atoms)
    if diff:
        raise ValueError("副节点 %s 复制会话与主节点坐标/几何不一致：%s" % (ep_url, diff))


def _canonicalize_condition_obj(obj: Any, parent_key: str = "") -> Any:
    """Canonicalize nested condition structures for order-insensitive member comparison."""
    key_lower = str(parent_key or "").strip().lower()
    if obj is None or isinstance(obj, (bool, int, str)):
        return obj
    if isinstance(obj, float):
        return round(obj, 4) if math.isfinite(obj) else None
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k in sorted(obj.keys(), key=lambda x: str(x)):
            v = _canonicalize_condition_obj(obj[k], parent_key=str(k))
            if v in (None, {}, []):
                continue
            out[str(k)] = v
        return out
    if isinstance(obj, (list, tuple, set)):
        items = [_canonicalize_condition_obj(v, parent_key=key_lower) for v in obj]
        if key_lower in _VECTOR_KEYS:
            return items
        if items and all(isinstance(v, int) and not isinstance(v, bool) for v in items):
            if key_lower in _INDEX_SET_KEYS or key_lower == "conditions" or key_lower:
                return sorted(set(items))
        if items and all(isinstance(v, (dict, list)) for v in items):
            items.sort(key=lambda v: json.dumps(v, sort_keys=True, ensure_ascii=False))
            return items
        if items and all(isinstance(v, str) for v in items):
            return sorted(items)
        return items
    return str(obj)


def _extract_raw_condition_members(view: dict[str, Any]) -> dict[str, Any]:
    """Extract canonicalized raw condition fields and explicit member index maps from a view."""
    structure = view.get("structure") if isinstance(view.get("structure"), dict) else {}
    fields: dict[str, Any] = {}
    for key in (
        "conditions",
        "hotspots",
        "layers",
        "restraints",
        "groups",
        "segments",
        "centroids",
        "condition_editors",
    ):
        top_val = _canonicalize_condition_obj(view.get(key), parent_key=key) if key in view else None
        sub_val = _canonicalize_condition_obj(structure.get(key), parent_key=key) if key in structure else None
        if top_val not in (None, {}, []):
            fields["view." + key] = top_val
        if sub_val not in (None, {}, []):
            fields["structure." + key] = sub_val

    annotation_members: dict[str, list[dict[str, Any]]] = {}
    raw_ann_entries: list[Any] = [
        *(view.get("annotations") or ()),
        *(structure.get("annotations") or ()),
        *(structure.get("condition_details") or ()),
    ]
    raw_summaries = structure.get("condition_summaries")
    if isinstance(raw_summaries, dict):
        for s_name, s_entry in raw_summaries.items():
            if isinstance(s_entry, dict):
                raw_ann_entries.append({"name": str(s_name), **s_entry})

    for entry in raw_ann_entries:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            continue
        rows: list[dict[str, Any]] = []
        values = entry.get("values")
        if isinstance(values, list) and values:
            for item in values:
                if not isinstance(item, dict):
                    continue
                raw_idx = item.get("atom_indices")
                if raw_idx is None:
                    raw_idx = item.get("indices")
                if raw_idx is None:
                    raw_idx = item.get("members")
                if isinstance(raw_idx, (list, tuple, set)):
                    idx_list = sorted({int(x) for x in raw_idx if isinstance(x, int) and not isinstance(x, bool)})
                else:
                    idx_list = None
                rows.append(
                    {
                        "value": _canonicalize_condition_obj(item.get("value")),
                        "count": int(item.get("count", len(idx_list) if idx_list is not None else 0) or 0),
                        "atom_indices": idx_list,
                    }
                )
        else:
            raw_idx = entry.get("atom_indices")
            if raw_idx is None:
                raw_idx = entry.get("indices")
            if raw_idx is None:
                raw_idx = entry.get("members")
            if isinstance(raw_idx, (list, tuple, set)):
                idx_list = sorted({int(x) for x in raw_idx if isinstance(x, int) and not isinstance(x, bool)})
            else:
                idx_list = None
            cnt = int(entry.get("count", len(idx_list) if idx_list is not None else 0) or 0)
            if cnt or idx_list:
                rows.append(
                    {
                        "value": _canonicalize_condition_obj(entry.get("value", True)),
                        "count": cnt,
                        "atom_indices": idx_list,
                    }
                )
        if not rows:
            continue
        rows.sort(key=lambda r: json.dumps(r, sort_keys=True, ensure_ascii=False))
        prev = annotation_members.get(name)
        has_new_indices = all(r["atom_indices"] is not None for r in rows)
        has_prev_indices = prev is not None and all(r["atom_indices"] is not None for r in prev)
        if prev is None or (has_new_indices and not has_prev_indices):
            annotation_members[name] = rows

    return {
        "fields": fields,
        "annotation_members": annotation_members,
    }


def _has_explicit_members_in_obj(obj: Any) -> bool:
    if isinstance(obj, (list, tuple, set)):
        return bool(obj)
    if isinstance(obj, dict):
        for k in ("atom_indices", "indices", "members", "atoms", "residue_indices", "pairs", "target", "restraints"):
            v = obj.get(k)
            if isinstance(v, (list, tuple, set)) and len(v) > 0:
                return True
        vals = obj.get("values")
        if isinstance(vals, list) and vals:
            return all(_has_explicit_members_in_obj(v) for v in vals if isinstance(v, dict))
    return False


def _find_unverifiable_conditions(
    view: dict[str, Any],
    snap: dict[str, Any],
    raw_members: dict[str, Any],
) -> set[str]:
    """Identify any active (count > 0) condition lacking member indices/targets to prove equivalence."""
    unverifiable: set[str] = set()
    verified_keys: set[str] = set()
    ann_members = raw_members.get("annotation_members") or {}
    raw_fields = raw_members.get("fields") or {}

    for name, items in (snap.get("annotations") or {}).items():
        all_verified = True
        any_positive = False
        for item in items:
            cnt = int(item.get("count", 0) or 0)
            if cnt <= 0:
                continue
            any_positive = True
            has_snap_members = bool(item.get("digest")) and int(item.get("atom_indices_count", 0) or 0) > 0
            raw_rows = ann_members.get(name) or []
            has_raw_members = bool(raw_rows) and all(
                isinstance(r.get("atom_indices"), list) and len(r["atom_indices"]) > 0
                for r in raw_rows
                if int(r.get("count", 0) or 0) > 0
            )
            if not (has_snap_members or has_raw_members):
                all_verified = False
                unverifiable.add(str(name))
        if any_positive and all_verified:
            verified_keys.add(str(name))

    for name, rows in (snap.get("groups") or {}).items():
        all_verified = True
        any_positive = False
        for row in rows:
            cnt = int(row.get("count", 0) or 0)
            if cnt <= 0:
                continue
            any_positive = True
            if not row.get("digest"):
                all_verified = False
                unverifiable.add(str(name))
        if any_positive and all_verified:
            verified_keys.add(str(name))

    for name, cmap in (snap.get("centroids") or {}).items():
        if cmap:
            verified_keys.add(str(name))

    if int(snap.get("restraints_count", 0) or 0) > 0:
        if snap.get("restraints_digest") or raw_fields.get("view.restraints") or raw_fields.get("structure.restraints"):
            verified_keys.add("restraints")
        else:
            unverifiable.add("restraints")

    if snap.get("segments") or raw_fields.get("view.segments") or raw_fields.get("structure.segments"):
        verified_keys.add("segments")

    # Inspect raw conditions dicts for count-only entries
    structure = view.get("structure") if isinstance(view.get("structure"), dict) else {}
    for container in (view.get("conditions"), structure.get("conditions")):
        if isinstance(container, dict):
            for ck, cv in container.items():
                if isinstance(cv, dict):
                    raw_cnt = cv.get("count", 0)
                    cnt = int(raw_cnt) if isinstance(raw_cnt, (int, float)) and not isinstance(raw_cnt, bool) else 0
                    if cnt > 0 and not _has_explicit_members_in_obj(cv):
                        unverifiable.add(str(ck))
                    elif _has_explicit_members_in_obj(cv):
                        verified_keys.add(str(ck))
                elif isinstance(cv, (list, tuple, set)) and len(cv) > 0:
                    verified_keys.add(str(ck))

    for key, cnt in (snap.get("condition_counts") or {}).items():
        if int(cnt or 0) <= 0:
            continue
        k_str = str(key)
        if k_str in verified_keys:
            continue
        if (
            raw_fields.get("view." + k_str)
            or raw_fields.get("structure." + k_str)
            or any(v_key.endswith("_" + k_str) for v_key in verified_keys)
        ):
            continue
        unverifiable.add(k_str)

    return unverifiable


def _verify_replicated_view_equivalence(
    expected_view: dict[str, Any],
    replicated_view: Any,
    ep_url: str,
    *,
    expected_cif: Optional[str] = None,
    replicated_cif: Optional[str] = None,
) -> None:
    """Verify structural, coordinate/element geometry, and exact condition member equivalence."""
    if not isinstance(replicated_view, dict):
        raise ValueError("副节点 %s 未返回有效的结构视图，已阻止提交。" % ep_url)
    exp_atoms, exp_chains, exp_ids = _extract_view_structure_summary(expected_view)
    rep_atoms, rep_chains, rep_ids = _extract_view_structure_summary(replicated_view)
    mismatches: list[str] = []
    geom_mismatches: list[str] = []
    if exp_atoms != rep_atoms:
        mismatches.append("原子数不一致 (%d != %d)" % (exp_atoms, rep_atoms))
    if exp_chains != rep_chains:
        mismatches.append("链列表不一致 (%s != %s)" % (exp_chains, rep_chains))
    if exp_ids != rep_ids:
        mismatches.append("atom_ids 不一致")

    # 1. Verify coordinate / element geometry via CIF (explicit args or embedded view.cif)
    exp_cif_text = expected_cif
    if not (isinstance(exp_cif_text, str) and exp_cif_text.strip()):
        exp_cif_text = expected_view.get("cif")
        if not (isinstance(exp_cif_text, str) and exp_cif_text.strip()):
            exp_struct = expected_view.get("structure")
            if isinstance(exp_struct, dict):
                exp_cif_text = exp_struct.get("cif")
    rep_cif_text = replicated_cif
    if not (isinstance(rep_cif_text, str) and rep_cif_text.strip()):
        rep_cif_text = replicated_view.get("cif")
        if not (isinstance(rep_cif_text, str) and rep_cif_text.strip()):
            rep_struct = replicated_view.get("structure")
            if isinstance(rep_struct, dict):
                rep_cif_text = rep_struct.get("cif")

    exp_cif_atoms = _canonical_cif_atoms(exp_cif_text) if isinstance(exp_cif_text, str) and exp_cif_text.strip() else []
    rep_cif_atoms = _canonical_cif_atoms(rep_cif_text) if isinstance(rep_cif_text, str) and rep_cif_text.strip() else []
    if exp_cif_atoms or rep_cif_atoms:
        if not exp_cif_atoms or not rep_cif_atoms:
            geom_mismatches.append("CIF 原子坐标缺失 (%d != %d)" % (len(exp_cif_atoms), len(rep_cif_atoms)))
        else:
            cif_diff = _compare_atom_records(exp_cif_atoms, rep_cif_atoms)
            if cif_diff:
                geom_mismatches.append(cif_diff)

    # 2. Verify coordinate / element geometry embedded directly in view.atoms / view.coords
    exp_view_atoms = _extract_view_atoms(expected_view)
    rep_view_atoms = _extract_view_atoms(replicated_view)
    if exp_view_atoms is not None or rep_view_atoms is not None:
        if exp_view_atoms is None or rep_view_atoms is None:
            geom_mismatches.append("视图原子坐标列表缺失")
        else:
            view_diff = _compare_atom_records(exp_view_atoms, rep_view_atoms)
            if view_diff:
                geom_mismatches.append(view_diff)

    # 3. Verify exact condition equivalence (snapshot + canonical raw members + no count-only ambiguity)
    exp_snap = extract_condition_snapshot(expected_view)
    rep_snap = extract_condition_snapshot(replicated_view)
    if rep_snap != exp_snap:
        mismatches.append("条件快照不一致")

    exp_raw_cond = _extract_raw_condition_members(expected_view)
    rep_raw_cond = _extract_raw_condition_members(replicated_view)
    if exp_raw_cond != rep_raw_cond:
        mismatches.append("条件成员索引不一致")

    unverifiable = _find_unverifiable_conditions(expected_view, exp_snap, exp_raw_cond) | _find_unverifiable_conditions(
        replicated_view, rep_snap, rep_raw_cond
    )
    if unverifiable:
        mismatches.append(
            "条件仅有计数且缺少成员索引，无法证明选区一致 (%s)" % ", ".join(sorted(unverifiable))
        )

    if geom_mismatches and not mismatches:
        raise ValueError(
            "副节点 %s 复制会话与主节点坐标/几何不一致：%s" % (ep_url, "；".join(geom_mismatches))
        )
    all_mismatches = [*geom_mismatches, *mismatches]
    if all_mismatches:
        raise ValueError(
            "副节点 %s 复制会话与主节点结构/坐标/几何/条件不一致：%s" % (ep_url, "；".join(all_mismatches))
        )


@dataclass
class JobShard:
    job_id: str
    batch_id: str
    shard_index: int
    endpoint_url: str
    backend_id: str
    session_id: str
    revision: int
    sample_count: int
    seed: int
    status: str = "pending"
    designs: list[Optional[str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    completed_at: Optional[float] = None
    lineage: dict[str, Any] = field(default_factory=dict)
    progress: dict[str, Any] = field(default_factory=dict)
    submitting: bool = False
    cancel_requested: bool = False
    cancel_in_flight: bool = False
    cancel_confirmed: bool = False
    cancel_post_sent: bool = False
    cancel_verify_attempts: int = 0
    submitted_to_server: bool = False
    expected_designs: int = 0
    state_gen: int = 0
    recovered_pending: bool = False
    empty_complete_polls: int = 0
    persist_failed: bool = False

    def __post_init__(self) -> None:
        self.error = _sanitize_error(self.error)
        self.warnings = sanitize_warnings(self.warnings)
        self.lineage = sanitize_lineage(self.lineage)
        self.progress = sanitize_progress(self.progress)

    @property
    def completed_samples(self) -> int:
        present = sum(1 for c in self.designs if isinstance(c, str) and c.strip())
        if present > 0:
            return present
        if isinstance(self.progress, dict):
            for key in ("completed_samples", "completed", "done"):
                val = self.progress.get(key)
                if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
                    return int(val)
        return 0

    def missing_indices(self) -> list[int]:
        """Return candidate indices where CIF data is missing or empty."""
        target = max(int(self.expected_designs), max(0, int(self.sample_count)), len(self.designs))
        missing: list[int] = []
        for idx in range(target):
            if idx >= len(self.designs):
                missing.append(idx)
            else:
                cif = self.designs[idx]
                if not isinstance(cif, str) or not cif.strip():
                    missing.append(idx)
        return missing

    def to_dict(self, include_cifs: bool = False) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "batch_id": self.batch_id,
            "shard_index": int(self.shard_index),
            "endpoint_url": self.endpoint_url,
            "backend_id": self.backend_id,
            "session_id": self.session_id,
            "revision": int(self.revision),
            "sample_count": int(self.sample_count),
            "seed": int(self.seed),
            "status": self.status,
            "designs": list(self.designs) if include_cifs else [],
            "warnings": sanitize_warnings(self.warnings),
            "error": _sanitize_error(self.error),
            "created_at": float(self.created_at),
            "updated_at": float(self.updated_at),
            "completed_at": float(self.completed_at) if self.completed_at is not None else None,
            "lineage": sanitize_lineage(self.lineage),
            "progress": sanitize_progress(self.progress),
            "submitting": bool(self.submitting),
            "cancel_requested": bool(self.cancel_requested),
            "cancel_confirmed": bool(self.cancel_confirmed),
            "cancel_post_sent": bool(self.cancel_post_sent),
            "cancel_verify_attempts": int(self.cancel_verify_attempts),
            "submitted_to_server": bool(self.submitted_to_server),
            "expected_designs": int(self.expected_designs),
            "state_gen": int(self.state_gen),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> JobShard:
        now = time.time()
        completed_raw = data.get("completed_at")
        status = str(data.get("status", "pending"))
        sample_count = int(data.get("sample_count", 1))
        raw_designs = data.get("designs")
        designs: list[Optional[str]] = []
        if isinstance(raw_designs, list):
            for item in raw_designs:
                if isinstance(item, str) and item.strip():
                    designs.append(item)
                else:
                    designs.append(None)

        if "expected_designs" in data and data["expected_designs"] is not None:
            expected_designs = max(0, int(data["expected_designs"]), max(0, sample_count), len(designs))
        elif designs:
            expected_designs = max(len(designs), max(0, sample_count))
        else:
            expected_designs = max(0, sample_count)

        if "submitted_to_server" in data and data["submitted_to_server"] is not None:
            submitted_to_server = bool(data["submitted_to_server"])
        else:
            submitted_to_server = status in ("queued", "running", "complete")

        if "cancel_confirmed" in data and data["cancel_confirmed"] is not None:
            cancel_confirmed = bool(data["cancel_confirmed"])
        else:
            cancel_confirmed = status == "cancelled"

        return cls(
            job_id=str(data["job_id"]),
            batch_id=str(data.get("batch_id", "")),
            shard_index=int(data.get("shard_index", 0)),
            endpoint_url=_normalize_url(str(data.get("endpoint_url", ""))),
            backend_id=str(data.get("backend_id", "default")),
            session_id=str(data.get("session_id", "")),
            revision=int(data.get("revision", 0)),
            sample_count=sample_count,
            seed=int(data.get("seed", 0)),
            status=status,
            designs=designs,
            warnings=sanitize_warnings(data.get("warnings") or []),
            error=_sanitize_error(data.get("error", "")),
            created_at=float(data.get("created_at", now)),
            updated_at=float(data.get("updated_at", now)),
            completed_at=float(completed_raw) if completed_raw is not None else None,
            lineage=sanitize_lineage(data.get("lineage") or {}),
            progress=sanitize_progress(data.get("progress") or {}),
            submitting=bool(data.get("submitting", False)),
            cancel_requested=bool(data.get("cancel_requested", False)),
            cancel_in_flight=False,
            cancel_confirmed=cancel_confirmed,
            cancel_post_sent=bool(data.get("cancel_post_sent", False)),
            cancel_verify_attempts=max(0, int(data.get("cancel_verify_attempts", 0) or 0)),
            submitted_to_server=submitted_to_server,
            expected_designs=expected_designs,
            state_gen=max(0, int(data.get("state_gen", 0) or 0)),
            recovered_pending=False,
            empty_complete_polls=0,
            persist_failed=False,
        )


@dataclass
class BatchRun:
    batch_id: str
    batch_number: int
    label: str
    input_session_id: str
    input_label: str
    input_revision: int
    round_number: int
    options: dict[str, Any] = field(default_factory=dict)
    fingerprint: str = ""
    shards: list[JobShard] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    notes: str = ""
    input_endpoint_url: str = ""

    @property
    def total_samples(self) -> int:
        return sum(max(0, int(s.sample_count)) for s in self.shards)

    @property
    def completed_samples(self) -> int:
        return sum(s.completed_samples for s in self.shards)

    @property
    def is_active(self) -> bool:
        return any(_shard_is_active(s) for s in self.shards)

    @property
    def status(self) -> str:
        if not self.shards:
            return "cancelled"
        if any(s.status == "running" or _shard_needs_designs(s) for s in self.shards):
            return "running"
        has_queued = any(s.status in ("pending", "queued") or s.submitting for s in self.shards)
        has_complete = any(s.status == "complete" for s in self.shards)
        if has_queued and has_complete:
            return "running"
        if has_queued:
            return "queued"
        if all(s.status == "complete" for s in self.shards):
            return "complete"
        if has_complete:
            return "partial"
        if all(s.status in ("cancelled", "stale") for s in self.shards):
            return "cancelled"
        return "failed"

    @property
    def elapsed_seconds(self) -> float:
        if self.is_active:
            return max(0.0, time.time() - self.created_at)
        end_times = [
            s.completed_at if s.completed_at is not None else s.updated_at
            for s in self.shards
        ]
        if not end_times:
            return 0.0
        return max(0.0, max(end_times) - self.created_at)

    def all_candidates(self) -> list[dict[str, Any]]:
        ordered_shards = sorted(self.shards, key=lambda s: s.shard_index)
        candidates: list[dict[str, Any]] = []
        slot_offset = 1
        for shard in ordered_shards:
            server_round = shard.lineage.get("round") if isinstance(shard.lineage, dict) else None
            round_num = int(server_round) if server_round is not None else int(self.round_number)
            shard_span = max(int(shard.expected_designs), max(0, int(shard.sample_count)), len(shard.designs))
            if shard.status == "complete":
                count = shard_span
            else:
                count = len(shard.designs)
            for candidate_index in range(count):
                raw_cif = shard.designs[candidate_index] if candidate_index < len(shard.designs) else None
                cif = raw_cif if (isinstance(raw_cif, str) and raw_cif.strip()) else None
                stable_index = slot_offset + candidate_index
                label = "第 %d 轮 · 设计 %d" % (round_num, stable_index)
                candidates.append(
                    {
                        "batch_id": self.batch_id,
                        "job_id": shard.job_id,
                        "candidate_index": candidate_index,
                        "display_index": stable_index,
                        "global_index": stable_index,
                        "label": label,
                        "cif": cif,
                        "missing": cif is None,
                        "endpoint_url": shard.endpoint_url,
                        "backend_id": shard.backend_id,
                        "seed": shard.seed,
                        "input_sid": self.input_session_id,
                        "input_revision": self.input_revision,
                        "round_number": round_num,
                    }
                )
            slot_offset += shard_span
        return candidates

    def backends_summary(self) -> str:
        if not self.shards:
            return ""
        endpoints = {s.endpoint_url for s in self.shards if s.endpoint_url}
        multi_endpoint = len(endpoints) > 1
        seen: list[str] = []
        for shard in sorted(self.shards, key=lambda s: s.shard_index):
            if multi_endpoint and shard.endpoint_url:
                host = urlsplit(shard.endpoint_url).netloc or shard.endpoint_url
                tag = "%s:%s" % (host, shard.backend_id)
            else:
                tag = shard.backend_id
            if tag not in seen:
                seen.append(tag)
        return ", ".join(seen)

    def to_dict(self, include_cifs: bool = False) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "batch_number": int(self.batch_number),
            "label": self.label,
            "input_session_id": self.input_session_id,
            "input_endpoint_url": _normalize_url(self.input_endpoint_url),
            "input_label": self.input_label,
            "input_revision": int(self.input_revision),
            "round_number": int(self.round_number),
            "options": dict(self.options),
            "fingerprint": self.fingerprint,
            "shards": [s.to_dict(include_cifs=include_cifs) for s in self.shards],
            "created_at": float(self.created_at),
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BatchRun:
        batch_id = str(data["batch_id"])
        shards = []
        for raw in data.get("shards") or []:
            item = dict(raw)
            item.setdefault("batch_id", batch_id)
            shards.append(JobShard.from_dict(item))
        return cls(
            batch_id=batch_id,
            batch_number=int(data.get("batch_number", 1)),
            label=str(data.get("label", "")),
            input_session_id=str(data.get("input_session_id", "")),
            input_label=str(data.get("input_label", "")),
            input_revision=int(data.get("input_revision", 0)),
            round_number=int(data.get("round_number", 1)),
            options=dict(data.get("options") or {}),
            fingerprint=str(data.get("fingerprint", "")),
            shards=shards,
            created_at=float(data.get("created_at", time.time())),
            notes=str(data.get("notes", "")),
            input_endpoint_url=_normalize_url(str(data.get("input_endpoint_url", ""))),
        )


def compute_fingerprint(
    session_id: str,
    revision: int,
    options: dict[str, Any],
    targets: Optional[list[tuple[str, str]]] = None,
    max_per_shard: int = 8,
) -> str:
    """Compute a canonical 16-hex-char SHA-256 fingerprint.

    When ``targets`` is non-empty, include the canonical ``plan_shards`` schedule
    so single-GPU vs multi-GPU shard plans yield distinct fingerprints. When
    ``targets`` is ``None`` or empty, preserve backward-compatible sampling-parameter
    hashing (ignoring ``backend``).
    """
    opts = options or {}
    filtered_options = {
        k: v for k, v in opts.items() if k != "backend"
    }
    payload: dict[str, Any] = {
        "session_id": str(session_id),
        "revision": int(revision),
        "options": filtered_options,
    }
    if targets:
        plans = plan_shards(
            total_samples=int(opts.get("samples", 1)),
            base_seed=int(opts.get("seed", 0)),
            targets=targets,
            max_per_shard=max_per_shard,
        )
        payload["schedule"] = [
            [p["endpoint_url"], p["backend_id"], int(p["sample_count"]), int(p["seed"])]
            for p in plans
        ]
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def plan_shards(
    total_samples: int,
    base_seed: int,
    targets: list[tuple[str, str]],
    max_per_shard: int = 8,
) -> list[dict[str, Any]]:
    """Distribute ``total_samples`` evenly across ``targets`` with bounded shard sizes and deterministic seeds.

    Args:
        total_samples: Total number of designs requested (>= 1).
        base_seed: Starting random seed.
        targets: Non-empty sequence of ``(endpoint_url, backend_id)`` tuples.
        max_per_shard: Maximum samples per shard (>= 1).

    Returns:
        List of shard plan dicts with keys ``endpoint_url``, ``backend_id``,
        ``sample_count``, ``seed``, and ``shard_index``.
    """
    total = int(total_samples)
    cap = int(max_per_shard)
    seed_start = int(base_seed)
    if total < 1:
        raise ValueError("total_samples must be >= 1")
    if cap < 1:
        raise ValueError("max_per_shard must be >= 1")
    if not targets:
        raise ValueError("targets must be non-empty")

    norm_targets = [(_normalize_url(ep), str(backend)) for ep, backend in targets]
    n_targets = len(norm_targets)
    base_q, rem = divmod(total, n_targets)

    # Split each active target's allocation into balanced chunks <= max_per_shard.
    per_target_chunks: list[tuple[str, str, list[int]]] = []
    for idx, (ep_url, backend_id) in enumerate(norm_targets):
        alloc = base_q + (1 if idx < rem else 0)
        if alloc <= 0:
            continue
        n_chunks = math.ceil(alloc / cap)
        cq, crem = divmod(alloc, n_chunks)
        chunks = [cq + (1 if j < crem else 0) for j in range(n_chunks)]
        per_target_chunks.append((ep_url, backend_id, chunks))

    # Interleave across targets by wave so every GPU starts immediately.
    max_waves = max(len(chunks) for _, _, chunks in per_target_chunks)
    plans: list[dict[str, Any]] = []
    offset = 0
    shard_index = 0
    for wave in range(max_waves):
        for ep_url, backend_id, chunks in per_target_chunks:
            if wave >= len(chunks):
                continue
            count = chunks[wave]
            plans.append(
                {
                    "endpoint_url": ep_url,
                    "backend_id": backend_id,
                    "sample_count": count,
                    "seed": (seed_start + offset) % _SEED_MODULUS,
                    "shard_index": shard_index,
                }
            )
            offset += count
            shard_index += 1
    return plans


def suggest_next_seed(current_seed: int, samples: int) -> int:
    """Return a non-overlapping next seed shifted by at least 1."""
    return (int(current_seed) + max(1, int(samples))) % _SEED_MODULUS


class JobManager:
    """Thread-safe multi-shard, multi-endpoint job and batch manager."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.batches: dict[str, BatchRun] = {}
        self._batch_counter: int = 0

    def find_duplicate(self, fingerprint: str) -> Optional[BatchRun]:
        if not fingerprint:
            return None
        with self._lock:
            for batch in reversed(list(self.batches.values())):
                if batch.fingerprint == fingerprint and batch.status not in ("failed", "cancelled"):
                    return batch
        return None

    def create_batch(
        self,
        input_session_id: str,
        input_label: str,
        input_revision: int,
        round_number: int,
        options: dict[str, Any],
        targets: list[tuple[str, str]],
        max_per_shard: int = 8,
        label: Optional[str] = None,
        input_endpoint_url: str = "",
    ) -> BatchRun:
        opts = dict(options or {})
        total_samples = int(opts.get("samples", 1))
        base_seed = int(opts.get("seed", 0))
        shard_plans = plan_shards(
            total_samples=total_samples,
            base_seed=base_seed,
            targets=targets,
            max_per_shard=max_per_shard,
        )
        fingerprint = compute_fingerprint(
            input_session_id,
            int(input_revision),
            opts,
            targets=targets,
            max_per_shard=max_per_shard,
        )
        now = time.time()
        batch_id = uuid.uuid4().hex

        with self._lock:
            self._batch_counter += 1
            batch_number = self._batch_counter
            batch_label = (
                str(label)
                if label is not None
                else "批次 %d · 第 %d 轮" % (batch_number, int(round_number))
            )
            shards = [
                JobShard(
                    job_id=uuid.uuid4().hex,
                    batch_id=batch_id,
                    shard_index=plan["shard_index"],
                    endpoint_url=plan["endpoint_url"],
                    backend_id=plan["backend_id"],
                    session_id=str(input_session_id),
                    revision=int(input_revision),
                    sample_count=plan["sample_count"],
                    seed=plan["seed"],
                    status="pending",
                    created_at=now,
                    updated_at=now,
                    expected_designs=plan["sample_count"],
                )
                for plan in shard_plans
            ]
            batch = BatchRun(
                batch_id=batch_id,
                batch_number=batch_number,
                label=batch_label,
                input_session_id=str(input_session_id),
                input_label=str(input_label or ""),
                input_revision=int(input_revision),
                round_number=int(round_number),
                options=opts,
                fingerprint=fingerprint,
                shards=shards,
                created_at=now,
                input_endpoint_url=_normalize_url(input_endpoint_url),
            )
            self.batches[batch_id] = batch
            return batch

    def _apply_shard_response(
        self,
        batch: BatchRun,
        shard: JobShard,
        result: dict[str, Any],
        *,
        allow_terminal_override: bool = False,
        extra_tokens: Iterable[str] = (),
    ) -> dict[str, Any]:
        """Apply a submit/job/cancel server response to a shard and return an event dict."""
        now = time.time()
        with self._lock:
            already_terminal = shard.status in _TERMINAL_STATUSES and not _shard_needs_designs(shard)
            if already_terminal and not allow_terminal_override:
                return {
                    "type": "shard_updated",
                    "batch_id": batch.batch_id,
                    "job_id": shard.job_id,
                    "shard_index": shard.shard_index,
                    "endpoint_url": shard.endpoint_url,
                    "backend_id": shard.backend_id,
                    "status": shard.status,
                    "designs_count": shard.completed_samples,
                    "warnings": list(shard.warnings),
                    "error": shard.error,
                    "ignored": True,
                    "batch_status": batch.status,
                }

            state = _normalize_server_status(result.get("status"))
            if (
                not allow_terminal_override
                and shard.status == "complete"
                and _shard_needs_designs(shard)
                and state not in ("complete", "failed", "stale")
            ):
                return {
                    "type": "shard_updated",
                    "batch_id": batch.batch_id,
                    "job_id": shard.job_id,
                    "shard_index": shard.shard_index,
                    "endpoint_url": shard.endpoint_url,
                    "backend_id": shard.backend_id,
                    "status": shard.status,
                    "designs_count": shard.completed_samples,
                    "warnings": list(shard.warnings),
                    "error": shard.error,
                    "ignored": True,
                    "batch_status": batch.status,
                }

            shard.submitted_to_server = True
            shard.recovered_pending = False
            shard.updated_at = now
            shard.state_gen += 1

            if isinstance(result.get("warnings"), list):
                shard.warnings = sanitize_warnings(result["warnings"], extra_tokens=extra_tokens)
            if isinstance(result.get("lineage"), dict):
                shard.lineage = sanitize_lineage(result["lineage"], extra_tokens=extra_tokens)
            if isinstance(result.get("progress"), dict):
                shard.progress = sanitize_progress(result["progress"], extra_tokens=extra_tokens)

            event_type = "shard_updated"
            all_shard_candidates: list[dict[str, Any]] = []
            newly_received_indices: list[int] = []

            def _merge_designs(raw_designs: Any) -> tuple[bool, list[int]]:
                parsed_map, incoming_span = _parse_incoming_designs(raw_designs)
                base_expected = max(int(shard.expected_designs), max(0, int(shard.sample_count)))
                target_len = max(base_expected, len(shard.designs), incoming_span)
                merged: list[Optional[str]] = [None] * target_len
                for idx, existing_cif in enumerate(shard.designs):
                    if idx < target_len and isinstance(existing_cif, str) and existing_cif.strip():
                        merged[idx] = existing_cif
                added_indices: list[int] = []
                for idx, incoming_cif in sorted(parsed_map.items()):
                    if idx >= len(merged):
                        merged.extend([None] * (idx + 1 - len(merged)))
                    if merged[idx] is None:
                        added_indices.append(idx)
                    merged[idx] = incoming_cif
                has_any_valid = any(c is not None for c in merged)
                if has_any_valid:
                    shard.designs = merged
                    shard.expected_designs = max(base_expected, len(merged))
                return has_any_valid, added_indices

            if state == "complete":
                shard.cancel_confirmed = False
                reported_samples = result.get("samples")
                try:
                    reported = int(reported_samples) if reported_samples is not None else 0
                except (TypeError, ValueError):
                    reported = 0
                shard.expected_designs = max(
                    int(shard.expected_designs),
                    max(0, int(shard.sample_count)),
                    max(0, reported),
                    len(shard.designs),
                )
                if "designs" not in result:
                    missing = shard.missing_indices()
                    if missing:
                        shard.empty_complete_polls += 1
                        if shard.empty_complete_polls >= _MAX_EMPTY_COMPLETE_POLLS:
                            shard.status = "failed"
                            shard.error = _sanitize_error("完成响应持续缺少有效结构。", extra_tokens=extra_tokens)
                            shard.completed_at = now
                            event_type = "shard_failed"
                        else:
                            shard.status = "complete"
                            shard.error = ""
                            shard.completed_at = None
                            if _WAITING_FOR_DESIGNS_WARNING not in shard.warnings:
                                shard.warnings.append(_WAITING_FOR_DESIGNS_WARNING)
                            event_type = "shard_updated"
                    else:
                        shard.empty_complete_polls = 0
                        shard.status = "complete"
                        shard.error = ""
                        if _WAITING_FOR_DESIGNS_WARNING in shard.warnings:
                            shard.warnings = [w for w in shard.warnings if w != _WAITING_FOR_DESIGNS_WARNING]
                        shard.completed_at = now
                        if shard.persist_failed and shard.designs:
                            event_type = "shard_complete"
                            all_shard_candidates = [
                                c for c in batch.all_candidates() if c["job_id"] == shard.job_id
                            ]
                        else:
                            event_type = "shard_updated"
                else:
                    raw_designs = result.get("designs")
                    _, newly_received_indices = _merge_designs(raw_designs)
                    missing = shard.missing_indices()
                    if not missing:
                        shard.empty_complete_polls = 0
                        shard.status = "complete"
                        shard.error = ""
                        if _WAITING_FOR_DESIGNS_WARNING in shard.warnings:
                            shard.warnings = [w for w in shard.warnings if w != _WAITING_FOR_DESIGNS_WARNING]
                        shard.completed_at = now
                        event_type = "shard_complete"
                        all_shard_candidates = [
                            c for c in batch.all_candidates() if c["job_id"] == shard.job_id
                        ]
                    elif newly_received_indices:
                        shard.empty_complete_polls = 0
                        shard.status = "complete"
                        shard.error = ""
                        shard.completed_at = None
                        event_type = "shard_candidates"
                    else:
                        shard.empty_complete_polls += 1
                        if shard.empty_complete_polls >= _MAX_EMPTY_COMPLETE_POLLS:
                            shard.status = "failed"
                            if shard.completed_samples == 0:
                                shard.error = _sanitize_error("完成响应持续缺少有效结构。", extra_tokens=extra_tokens)
                            else:
                                shard.error = _sanitize_error(
                                    "完成响应持续缺少部分有效结构（缺少索引：%s）。"
                                    % ", ".join(str(i) for i in missing),
                                    extra_tokens=extra_tokens,
                                )
                            shard.completed_at = now
                            event_type = "shard_failed"
                        else:
                            shard.status = "complete"
                            shard.error = ""
                            shard.completed_at = None
                            if _WAITING_FOR_DESIGNS_WARNING not in shard.warnings:
                                shard.warnings.append(_WAITING_FOR_DESIGNS_WARNING)
                            event_type = "shard_updated"
            elif state in ("queued", "running"):
                shard.empty_complete_polls = 0
                shard.status = state
                shard.error = ""
                if _WAITING_FOR_DESIGNS_WARNING in shard.warnings:
                    shard.warnings = [w for w in shard.warnings if w != _WAITING_FOR_DESIGNS_WARNING]
                if allow_terminal_override:
                    shard.completed_at = None
                    shard.cancel_confirmed = False
                if "designs" in result and result.get("designs"):
                    has_any_valid, newly_received_indices = _merge_designs(result.get("designs"))
                    if has_any_valid and newly_received_indices:
                        event_type = "shard_candidates"
                    else:
                        event_type = "shard_updated"
                else:
                    event_type = "shard_updated"
            elif state in ("cancelled", "stale"):
                shard.empty_complete_polls = 0
                shard.status = state
                if state == "cancelled":
                    shard.cancel_confirmed = True
                else:
                    shard.cancel_confirmed = False
                shard.completed_at = now
                event_type = "shard_updated"
            elif state == "failed":
                shard.empty_complete_polls = 0
                shard.cancel_confirmed = False
                shard.status = "failed"
                shard.error = _sanitize_error(
                    result.get("error") or "生成失败，请保留任务 ID 查看后端证据。",
                    extra_tokens=extra_tokens,
                )
                shard.completed_at = now
                event_type = "shard_failed"
            else:
                if shard.status == "pending":
                    shard.status = "running"
                if "designs" in result and result.get("designs"):
                    has_any_valid, newly_received_indices = _merge_designs(result.get("designs"))
                    if has_any_valid and newly_received_indices:
                        event_type = "shard_candidates"
                    else:
                        event_type = "shard_updated"
                else:
                    event_type = "shard_updated"

            newly_received: list[dict[str, Any]] = []
            if newly_received_indices:
                new_idx_set = set(newly_received_indices)
                newly_received = [
                    c
                    for c in batch.all_candidates()
                    if c["job_id"] == shard.job_id and c["candidate_index"] in new_idx_set and c.get("cif")
                ]

            event: dict[str, Any] = {
                "type": event_type,
                "batch_id": batch.batch_id,
                "job_id": shard.job_id,
                "shard_index": shard.shard_index,
                "endpoint_url": shard.endpoint_url,
                "backend_id": shard.backend_id,
                "status": shard.status,
                "designs_count": shard.completed_samples,
                "warnings": list(shard.warnings),
                "error": shard.error,
                "batch_status": batch.status,
            }
            if shard.status == "cancelled":
                event["cancel_requested"] = bool(shard.cancel_requested)
                event["cancelled"] = True
                event["confirmed"] = bool(shard.cancel_confirmed)
            elif shard.cancel_requested:
                event["cancel_requested"] = True
                event["cancelled"] = False
                event["confirmed"] = False
            if all_shard_candidates:
                event["candidates"] = all_shard_candidates
            elif newly_received:
                event["candidates"] = newly_received
            if newly_received:
                event["new_candidates"] = newly_received
            return event

    def _dispatch_on_shard_events(
        self,
        batch: BatchRun,
        shard: JobShard,
        shard_events: list[dict[str, Any]],
        on_shard_events: Optional[Callable[[list[dict[str, Any]]], None]],
    ) -> Optional[dict[str, Any]]:
        """Invoke per-shard persistence callback immediately, surfacing any failure as a persist_error event."""
        if on_shard_events is None or not shard_events:
            return None
        try:
            on_shard_events(shard_events)
        except Exception as exc:
            now = time.time()
            safe_err = _sanitize_error(exc)
            with self._lock:
                shard.persist_failed = True
                if shard.status == "complete":
                    shard.completed_at = None
                shard.updated_at = now
                shard.state_gen += 1
                cur_status = shard.status
                b_status = batch.status
            return {
                "type": "persist_error",
                "batch_id": batch.batch_id,
                "job_id": shard.job_id,
                "shard_index": shard.shard_index,
                "endpoint_url": shard.endpoint_url,
                "backend_id": shard.backend_id,
                "status": cur_status,
                "error": safe_err,
                "persist_failed": True,
                "batch_status": b_status,
            }
        with self._lock:
            if shard.persist_failed:
                shard.persist_failed = False
                if shard.status == "complete" and not shard.missing_indices() and shard.completed_at is None:
                    shard.completed_at = time.time()
                shard.state_gen += 1
        return None

    def _execute_cancel_locked_and_remote(
        self,
        batch: BatchRun,
        shard: JobShard,
        api: Optional[ApiClient],
    ) -> dict[str, Any]:
        """Single-executor remote cancellation for one shard guarded by ``cancel_in_flight``."""
        now = time.time()
        with self._lock:
            if shard.status in _TERMINAL_STATUSES:
                is_cancelled = shard.status == "cancelled"
                return {
                    "type": "shard_updated",
                    "batch_id": batch.batch_id,
                    "job_id": shard.job_id,
                    "shard_index": shard.shard_index,
                    "endpoint_url": shard.endpoint_url,
                    "backend_id": shard.backend_id,
                    "status": shard.status,
                    "cancel_requested": bool(shard.cancel_requested),
                    "cancelled": is_cancelled,
                    "confirmed": bool(shard.cancel_confirmed) if is_cancelled else False,
                    "skipped": True,
                    "error": shard.error,
                    "batch_status": batch.status,
                }
            if shard.cancel_in_flight:
                return {
                    "type": "shard_updated",
                    "batch_id": batch.batch_id,
                    "job_id": shard.job_id,
                    "shard_index": shard.shard_index,
                    "endpoint_url": shard.endpoint_url,
                    "backend_id": shard.backend_id,
                    "status": shard.status,
                    "cancel_requested": True,
                    "cancelled": False,
                    "confirmed": False,
                    "skipped": True,
                    "error": "",
                    "batch_status": batch.status,
                }
            if api is None:
                shard.cancel_requested = True
                shard.cancel_confirmed = False
                shard.updated_at = now
                shard.state_gen += 1
                err_msg = _sanitize_error(
                    "目标端点离线，未能取消远端任务：%s" % _normalize_url(shard.endpoint_url)
                )
                return {
                    "type": "shard_updated",
                    "batch_id": batch.batch_id,
                    "job_id": shard.job_id,
                    "shard_index": shard.shard_index,
                    "endpoint_url": shard.endpoint_url,
                    "backend_id": shard.backend_id,
                    "status": shard.status,
                    "cancel_requested": True,
                    "cancelled": False,
                    "confirmed": False,
                    "error": err_msg,
                    "batch_status": batch.status,
                }
            shard.cancel_requested = True
            shard.cancel_in_flight = True
            shard.updated_at = now

        extra_tokens = _api_extra_tokens(api)
        try:
            cancel_res = _call_cancel(api, shard.job_id)
        except ApiError as exc:
            now_err = time.time()
            safe_err = _sanitize_error(exc, extra_tokens=extra_tokens)
            with self._lock:
                shard.cancel_in_flight = False
                if shard.status in ("complete", "failed"):
                    shard.cancel_confirmed = False
                    shard.updated_at = now_err
                    return {
                        "type": "shard_updated",
                        "batch_id": batch.batch_id,
                        "job_id": shard.job_id,
                        "shard_index": shard.shard_index,
                        "endpoint_url": shard.endpoint_url,
                        "backend_id": shard.backend_id,
                        "status": shard.status,
                        "cancel_requested": True,
                        "cancelled": False,
                        "confirmed": False,
                        "error": shard.error,
                        "batch_status": batch.status,
                    }
                if shard.status == "cancelled":
                    return {
                        "type": "shard_updated",
                        "batch_id": batch.batch_id,
                        "job_id": shard.job_id,
                        "shard_index": shard.shard_index,
                        "endpoint_url": shard.endpoint_url,
                        "backend_id": shard.backend_id,
                        "status": "cancelled",
                        "cancel_requested": True,
                        "cancelled": True,
                        "confirmed": bool(shard.cancel_confirmed),
                        "error": shard.error,
                        "batch_status": batch.status,
                    }
                if exc.status == 404 and not shard.submitted_to_server:
                    shard.status = "cancelled"
                    shard.recovered_pending = False
                    shard.cancel_requested = True
                    shard.cancel_post_sent = True
                    shard.cancel_confirmed = True
                    shard.error = ""
                    shard.updated_at = now_err
                    shard.completed_at = now_err
                    shard.state_gen += 1
                    return {
                        "type": "shard_updated",
                        "batch_id": batch.batch_id,
                        "job_id": shard.job_id,
                        "shard_index": shard.shard_index,
                        "endpoint_url": shard.endpoint_url,
                        "backend_id": shard.backend_id,
                        "status": "cancelled",
                        "cancel_requested": True,
                        "cancelled": True,
                        "confirmed": True,
                        "error": "",
                        "batch_status": batch.status,
                    }
                shard.cancel_requested = True
                shard.cancel_post_sent = True
                shard.cancel_confirmed = False
                shard.updated_at = now_err
                shard.state_gen += 1
                cur_status = shard.status
                b_status = batch.status
                retry_poll = exc.status == 404 and bool(shard.submitted_to_server)
            ev: dict[str, Any] = {
                "type": "shard_updated",
                "batch_id": batch.batch_id,
                "job_id": shard.job_id,
                "shard_index": shard.shard_index,
                "endpoint_url": shard.endpoint_url,
                "backend_id": shard.backend_id,
                "status": cur_status,
                "cancel_requested": True,
                "cancelled": False,
                "confirmed": False,
                "error": safe_err,
                "batch_status": b_status,
            }
            if retry_poll:
                ev["_retry_poll"] = True
            return ev
        except Exception as exc:
            now_err = time.time()
            safe_err = _sanitize_error(exc, extra_tokens=extra_tokens)
            with self._lock:
                shard.cancel_in_flight = False
                if shard.status in ("complete", "failed"):
                    shard.cancel_confirmed = False
                    shard.updated_at = now_err
                    return {
                        "type": "shard_updated",
                        "batch_id": batch.batch_id,
                        "job_id": shard.job_id,
                        "shard_index": shard.shard_index,
                        "endpoint_url": shard.endpoint_url,
                        "backend_id": shard.backend_id,
                        "status": shard.status,
                        "cancel_requested": True,
                        "cancelled": False,
                        "confirmed": False,
                        "error": shard.error,
                        "batch_status": batch.status,
                    }
                shard.cancel_requested = True
                shard.cancel_post_sent = True
                shard.cancel_confirmed = False
                shard.updated_at = now_err
                shard.state_gen += 1
                cur_status = shard.status
                b_status = batch.status
            return {
                "type": "shard_updated",
                "batch_id": batch.batch_id,
                "job_id": shard.job_id,
                "shard_index": shard.shard_index,
                "endpoint_url": shard.endpoint_url,
                "backend_id": shard.backend_id,
                "status": cur_status,
                "cancel_requested": True,
                "cancelled": False,
                "confirmed": False,
                "error": safe_err,
                "batch_status": b_status,
            }

        now_ok = time.time()
        with self._lock:
            shard.cancel_in_flight = False
            shard.cancel_post_sent = True
            # Concurrency guard: never overwrite an already complete/failed shard with a cancel response.
            if shard.status in ("complete", "failed"):
                shard.cancel_confirmed = False
                shard.updated_at = now_ok
                return {
                    "type": "shard_updated",
                    "batch_id": batch.batch_id,
                    "job_id": shard.job_id,
                    "shard_index": shard.shard_index,
                    "endpoint_url": shard.endpoint_url,
                    "backend_id": shard.backend_id,
                    "status": shard.status,
                    "cancel_requested": True,
                    "cancelled": False,
                    "confirmed": False,
                    "error": shard.error,
                    "batch_status": batch.status,
                }

            resp_status = (
                _normalize_server_status(cancel_res.get("status"))
                if isinstance(cancel_res, dict)
                else ""
            )
            # If the server reports another terminal status (complete/failed/stale), accept it truthfully.
            if isinstance(cancel_res, dict) and resp_status in ("complete", "failed", "stale"):
                ev = self._apply_shard_response(batch, shard, cancel_res, extra_tokens=extra_tokens)
                shard.cancel_confirmed = False
                ev = dict(ev)
                ev["cancel_requested"] = True
                ev["cancelled"] = False
                ev["confirmed"] = False
                return ev

            if _is_cancel_confirmed(cancel_res):
                if isinstance(cancel_res, dict) and resp_status == "cancelled":
                    ev = self._apply_shard_response(batch, shard, cancel_res, extra_tokens=extra_tokens)
                    shard.status = "cancelled"
                    shard.recovered_pending = False
                    shard.cancel_requested = True
                    shard.cancel_confirmed = True
                    ev = dict(ev)
                    ev["status"] = "cancelled"
                    ev["cancel_requested"] = True
                    ev["cancelled"] = True
                    ev["confirmed"] = True
                    return ev
                shard.status = "cancelled"
                shard.recovered_pending = False
                shard.cancel_requested = True
                shard.cancel_confirmed = True
                shard.updated_at = now_ok
                shard.completed_at = now_ok
                shard.state_gen += 1
                return {
                    "type": "shard_updated",
                    "batch_id": batch.batch_id,
                    "job_id": shard.job_id,
                    "shard_index": shard.shard_index,
                    "endpoint_url": shard.endpoint_url,
                    "backend_id": shard.backend_id,
                    "status": "cancelled",
                    "cancel_requested": True,
                    "cancelled": True,
                    "confirmed": True,
                    "error": "",
                    "batch_status": batch.status,
                }

            # Unconfirmed cancel response (e.g., {}, {"ok": True}, {"cancelled": False}, {"status": "running"}, non-dict)
            if isinstance(cancel_res, dict) and resp_status in ("queued", "running"):
                ev = self._apply_shard_response(batch, shard, cancel_res, extra_tokens=extra_tokens)
                shard.cancel_requested = True
                shard.cancel_post_sent = True
                shard.cancel_confirmed = False
                ev = dict(ev)
                ev["cancel_requested"] = True
                ev["cancelled"] = False
                ev["confirmed"] = False
                return ev

            shard.cancel_requested = True
            shard.cancel_post_sent = True
            shard.cancel_confirmed = False
            shard.updated_at = now_ok
            shard.state_gen += 1
            err_msg = _sanitize_error(
                "服务端未确认取消状态，将在轮询时核验远端任务状态。",
                extra_tokens=extra_tokens,
            )
            return {
                "type": "shard_updated",
                "batch_id": batch.batch_id,
                "job_id": shard.job_id,
                "shard_index": shard.shard_index,
                "endpoint_url": shard.endpoint_url,
                "backend_id": shard.backend_id,
                "status": shard.status,
                "cancel_requested": True,
                "cancelled": False,
                "confirmed": False,
                "error": err_msg,
                "batch_status": batch.status,
            }

    def submit_batch_sync(
        self,
        batch: BatchRun,
        api_resolver: Callable[[str], Optional[ApiClient]],
        input_cif_provider: Optional[Callable[[], str]] = None,
        parse_options: Optional[dict[str, Any]] = None,
        primary_endpoint_url: Optional[str] = None,
        input_cif_snapshot: Optional[str] = None,
        expected_view: Optional[dict[str, Any]] = None,
        on_shard_events: Optional[Callable[[list[dict[str, Any]]], None]] = None,
    ) -> list[dict[str, Any]]:
        """Submit all shards of ``batch`` concurrently across endpoints/GPUs."""
        with self._lock:
            shards = list(batch.shards)
        if not shards:
            return []

        primary_url = (
            _normalize_url(primary_endpoint_url)
            if primary_endpoint_url
            else _normalize_url(shards[0].endpoint_url)
        )

        pinned_cif: Optional[str] = None
        if isinstance(input_cif_snapshot, str) and input_cif_snapshot.strip():
            pinned_cif = input_cif_snapshot

        cif_lock = threading.Lock()
        cif_box: dict[str, str] = {}
        remote_locks_guard = threading.Lock()
        remote_locks: dict[str, threading.Lock] = {}
        remote_sessions: dict[str, tuple[str, int]] = {}
        remote_errors: dict[str, str] = {}

        def get_input_cif() -> str:
            if pinned_cif is not None:
                return pinned_cif
            with cif_lock:
                if "cif" not in cif_box:
                    if input_cif_provider is None:
                        raise ValueError("缺少有效输入 CIF，无法在远程端点创建会话。")
                    cif_value = input_cif_provider()
                    if not isinstance(cif_value, str) or not cif_value.strip():
                        raise ValueError("输入 CIF 为空，无法在远程端点创建会话。")
                    cif_box["cif"] = cif_value
                return cif_box["cif"]

        def get_remote_session(ep_url: str, remote_api: ApiClient) -> tuple[str, int]:
            with remote_locks_guard:
                ep_lock = remote_locks.setdefault(ep_url, threading.Lock())
            with ep_lock:
                if ep_url in remote_sessions:
                    return remote_sessions[ep_url]
                if ep_url in remote_errors:
                    raise ValueError(remote_errors[ep_url])
                try:
                    cif = get_input_cif()
                    base_name = (batch.input_label or "input").strip() or "input"
                    if not base_name.lower().endswith((".cif", ".mmcif")):
                        base_name = base_name + ".cif"
                    # Do NOT pass destructive UI parse_options when replicating an
                    # already-parsed annotated CIF snapshot to a secondary endpoint.
                    created = remote_api.create_session(cif=cif, name=base_name)
                    remote_sid = str(created["session_id"])
                    remote_rev = created.get("revision")
                    if remote_rev is None and isinstance(created.get("structure"), dict):
                        remote_rev = created["structure"].get("revision")
                    sec_cif: Optional[str] = None
                    cif_fn = getattr(remote_api, "cif", None)
                    if callable(cif_fn):
                        sec_cif = cif_fn(remote_sid)
                    if expected_view is not None:
                        sec_view = remote_api.view(remote_sid)
                        _verify_replicated_view_equivalence(
                            expected_view,
                            sec_view,
                            ep_url,
                            expected_cif=cif,
                            replicated_cif=sec_cif,
                        )
                        if remote_rev is None and isinstance(sec_view, dict):
                            remote_rev = sec_view.get("revision")
                    elif callable(cif_fn):
                        _verify_replicated_cif_equivalence(cif, sec_cif, ep_url)
                    pair = (remote_sid, int(remote_rev or 0))
                    remote_sessions[ep_url] = pair
                    return pair
                except Exception as exc:
                    err_text = _sanitize_error(exc, extra_tokens=_api_extra_tokens(remote_api))
                    remote_errors[ep_url] = err_text
                    raise ValueError(err_text) from None

        def _local_cancel_event(shard: JobShard) -> dict[str, Any]:
            now_cancel = time.time()
            shard.cancel_requested = True
            shard.cancel_confirmed = True
            shard.status = "cancelled"
            shard.recovered_pending = False
            shard.submitting = False
            shard.updated_at = now_cancel
            if shard.completed_at is None:
                shard.completed_at = now_cancel
            shard.state_gen += 1
            return {
                "type": "shard_updated",
                "batch_id": batch.batch_id,
                "job_id": shard.job_id,
                "shard_index": shard.shard_index,
                "endpoint_url": shard.endpoint_url,
                "backend_id": shard.backend_id,
                "status": "cancelled",
                "cancel_requested": True,
                "cancelled": True,
                "confirmed": True,
                "error": shard.error,
                "batch_status": batch.status,
            }

        def submit_one(shard: JobShard) -> dict[str, Any]:
            ep_url = _normalize_url(shard.endpoint_url)
            with self._lock:
                if shard.cancel_requested or shard.status == "cancelled":
                    return _local_cancel_event(shard)
                if shard.status in _TERMINAL_STATUSES:
                    b_status = batch.status
                    return {
                        "type": "shard_updated",
                        "batch_id": batch.batch_id,
                        "job_id": shard.job_id,
                        "shard_index": shard.shard_index,
                        "endpoint_url": shard.endpoint_url,
                        "backend_id": shard.backend_id,
                        "status": shard.status,
                        "error": shard.error,
                        "batch_status": b_status,
                    }
                shard.submitting = True
                shard.updated_at = time.time()
                shard.state_gen += 1

            api = api_resolver(ep_url)
            extra_tokens = _api_extra_tokens(api)
            if api is None:
                now = time.time()
                with self._lock:
                    shard.submitting = False
                    if shard.cancel_requested or shard.status == "cancelled":
                        return _local_cancel_event(shard)
                    shard.status = "failed"
                    shard.recovered_pending = False
                    shard.error = _sanitize_error("目标端点未连接：%s" % ep_url)
                    shard.updated_at = now
                    shard.completed_at = now
                    shard.state_gen += 1
                    b_status = batch.status
                return {
                    "type": "shard_failed",
                    "batch_id": batch.batch_id,
                    "job_id": shard.job_id,
                    "shard_index": shard.shard_index,
                    "endpoint_url": shard.endpoint_url,
                    "backend_id": shard.backend_id,
                    "status": "failed",
                    "error": shard.error,
                    "recoverable": False,
                    "batch_status": b_status,
                }

            # Prepare secondary endpoint session before POST /api/pymol/jobs
            if ep_url != primary_url:
                try:
                    remote_sid, remote_rev = get_remote_session(ep_url, api)
                except Exception as exc:
                    now = time.time()
                    safe_err = _sanitize_error(exc, extra_tokens=extra_tokens)
                    with self._lock:
                        shard.submitting = False
                        if shard.cancel_requested or shard.status == "cancelled":
                            return _local_cancel_event(shard)
                        shard.status = "failed"
                        shard.recovered_pending = False
                        shard.error = safe_err
                        shard.updated_at = now
                        shard.completed_at = now
                        shard.state_gen += 1
                        b_status = batch.status
                    return {
                        "type": "shard_failed",
                        "batch_id": batch.batch_id,
                        "job_id": shard.job_id,
                        "shard_index": shard.shard_index,
                        "endpoint_url": shard.endpoint_url,
                        "backend_id": shard.backend_id,
                        "status": "failed",
                        "error": safe_err,
                        "recoverable": False,
                        "batch_status": b_status,
                    }
                with self._lock:
                    shard.session_id = remote_sid
                    shard.revision = remote_rev
                    shard.updated_at = time.time()

            with self._lock:
                if shard.cancel_requested or shard.status == "cancelled":
                    return _local_cancel_event(shard)
                shard_options = dict(batch.options)
                shard_options["samples"] = shard.sample_count
                shard_options["seed"] = shard.seed
                if shard.backend_id and shard.backend_id != "default":
                    shard_options["backend"] = shard.backend_id
                else:
                    shard_options.pop("backend", None)
                payload = {
                    "job_id": shard.job_id,
                    "session_id": shard.session_id,
                    "revision": shard.revision,
                    "options": shard_options,
                }

            try:
                result = api.submit(payload)
            except Exception as exc:
                now = time.time()
                safe_err = _sanitize_error(exc, extra_tokens=extra_tokens)
                definite_reject = (
                    isinstance(exc, ApiError)
                    and exc.status in _DEFINITE_REJECT_STATUSES
                )
                if definite_reject:
                    with self._lock:
                        shard.submitting = False
                        if shard.cancel_requested or shard.status == "cancelled":
                            return _local_cancel_event(shard)
                        shard.status = "failed"
                        shard.recovered_pending = False
                        shard.error = safe_err
                        shard.updated_at = now
                        shard.completed_at = now
                        shard.state_gen += 1
                        b_status = batch.status
                    return {
                        "type": "shard_failed",
                        "batch_id": batch.batch_id,
                        "job_id": shard.job_id,
                        "shard_index": shard.shard_index,
                        "endpoint_url": shard.endpoint_url,
                        "backend_id": shard.backend_id,
                        "status": "failed",
                        "error": safe_err,
                        "recoverable": False,
                        "batch_status": b_status,
                    }
                # Network timeout / unknown submit outcome: mark submitted_to_server=True
                # and keep shard active/pollable — NEVER auto-resubmit.
                with self._lock:
                    shard.submitting = False
                    shard.submitted_to_server = True
                    shard.recovered_pending = False
                    if shard.status == "pending":
                        shard.status = "queued"
                    shard.error = safe_err
                    shard.updated_at = now
                    shard.completed_at = None
                    shard.state_gen += 1
                    cur_status = shard.status
                    b_status = batch.status
                    need_cancel = (
                        shard.cancel_requested
                        and not shard.cancel_confirmed
                        and shard.status not in _TERMINAL_STATUSES
                    )
                if need_cancel:
                    cancel_ev = self._execute_cancel_locked_and_remote(batch, shard, api)
                    if cancel_ev.get("confirmed"):
                        return cancel_ev
                    return {
                        "type": "shard_updated",
                        "batch_id": batch.batch_id,
                        "job_id": shard.job_id,
                        "shard_index": shard.shard_index,
                        "endpoint_url": shard.endpoint_url,
                        "backend_id": shard.backend_id,
                        "status": cancel_ev.get("status", cur_status),
                        "cancel_requested": True,
                        "cancelled": False,
                        "confirmed": False,
                        "error": cancel_ev.get("error") or safe_err,
                        "recoverable": True,
                        "batch_status": cancel_ev.get("batch_status", b_status),
                    }
                return {
                    "type": "shard_updated",
                    "batch_id": batch.batch_id,
                    "job_id": shard.job_id,
                    "shard_index": shard.shard_index,
                    "endpoint_url": shard.endpoint_url,
                    "backend_id": shard.backend_id,
                    "status": cur_status,
                    "error": safe_err,
                    "recoverable": True,
                    "batch_status": b_status,
                }

            with self._lock:
                shard.submitting = False
                shard.submitted_to_server = True
                shard.recovered_pending = False
                shard.state_gen += 1
                event = self._apply_shard_response(batch, shard, result, extra_tokens=extra_tokens)
                need_cancel = (
                    shard.cancel_requested
                    and not shard.cancel_confirmed
                    and shard.status not in _TERMINAL_STATUSES
                )

            if need_cancel:
                cancel_ev = self._execute_cancel_locked_and_remote(batch, shard, api)
                if not cancel_ev.get("skipped") or cancel_ev.get("confirmed"):
                    if event.get("new_candidates") and not cancel_ev.get("new_candidates"):
                        cancel_ev = dict(cancel_ev, new_candidates=event["new_candidates"])
                    event = cancel_ev
            return event

        workers = max(1, min(8, len(shards)))
        indexed_events: list[tuple[int, int, dict[str, Any]]] = []
        seq = 0
        with ThreadPoolExecutor(max_workers=workers) as executor:
            future_to_shard = {executor.submit(submit_one, shard): shard for shard in shards}
            for fut in as_completed(future_to_shard):
                shard = future_to_shard[fut]
                ev = fut.result()
                seq += 1
                indexed_events.append((shard.shard_index, seq, ev))
                persist_err = self._dispatch_on_shard_events(batch, shard, [ev], on_shard_events)
                if persist_err is not None:
                    seq += 1
                    indexed_events.append((shard.shard_index, seq, persist_err))
        indexed_events.sort(key=lambda item: (item[0], item[1]))
        return [item[2] for item in indexed_events]

    def poll_active_sync(
        self,
        api_resolver: Callable[[str], Optional[ApiClient]],
        on_shard_events: Optional[Callable[[list[dict[str, Any]]], None]] = None,
    ) -> list[dict[str, Any]]:
        """Concurrently poll queued/running shards, recovered pending shards, and complete shards missing CIFs."""
        with self._lock:
            targets: list[tuple[BatchRun, JobShard]] = [
                (batch, shard)
                for batch in self.batches.values()
                for shard in batch.shards
                if _shard_is_pollable(shard)
            ]
        if not targets:
            return []

        def poll_one(batch: BatchRun, shard: JobShard) -> dict[str, Any]:
            with self._lock:
                if shard.status in _TERMINAL_STATUSES and not _shard_needs_designs(shard):
                    return {
                        "type": "shard_updated",
                        "batch_id": batch.batch_id,
                        "job_id": shard.job_id,
                        "shard_index": shard.shard_index,
                        "endpoint_url": shard.endpoint_url,
                        "backend_id": shard.backend_id,
                        "status": shard.status,
                        "error": shard.error,
                        "ignored": True,
                        "batch_status": batch.status,
                    }
                if shard.status == "pending" and (not shard.recovered_pending or shard.submitting):
                    return {
                        "type": "shard_updated",
                        "batch_id": batch.batch_id,
                        "job_id": shard.job_id,
                        "shard_index": shard.shard_index,
                        "endpoint_url": shard.endpoint_url,
                        "backend_id": shard.backend_id,
                        "status": shard.status,
                        "error": shard.error,
                        "ignored": True,
                        "batch_status": batch.status,
                    }
                snap_gen = shard.state_gen
                pending_cancel = (
                    shard.cancel_requested
                    and not shard.cancel_confirmed
                    and shard.status not in _TERMINAL_STATUSES
                )
                need_initial_cancel_post = (
                    pending_cancel
                    and not shard.cancel_post_sent
                    and not shard.cancel_in_flight
                )

            api = api_resolver(_normalize_url(shard.endpoint_url))
            extra_tokens = _api_extra_tokens(api)
            if api is None:
                with self._lock:
                    b_status = batch.status
                    cur_status = shard.status
                return {
                    "type": "shard_updated",
                    "batch_id": batch.batch_id,
                    "job_id": shard.job_id,
                    "shard_index": shard.shard_index,
                    "endpoint_url": shard.endpoint_url,
                    "backend_id": shard.backend_id,
                    "status": cur_status,
                    "error": _sanitize_error("目标端点未连接"),
                    "transient": True,
                    "offline": True,
                    "batch_status": b_status,
                }

            if need_initial_cancel_post:
                cancel_ev = self._execute_cancel_locked_and_remote(batch, shard, api)
                retry_poll = bool(cancel_ev.pop("_retry_poll", False))
                if not retry_poll:
                    return cancel_ev
                with self._lock:
                    snap_gen = shard.state_gen

            try:
                result = api.job(shard.job_id)
                event = self._apply_shard_response(batch, shard, result, extra_tokens=extra_tokens)
                need_followup_cancel = False
                with self._lock:
                    if (
                        shard.cancel_requested
                        and not shard.cancel_confirmed
                        and not shard.cancel_in_flight
                        and shard.status not in _TERMINAL_STATUSES
                    ):
                        if not shard.cancel_post_sent:
                            need_followup_cancel = True
                        elif shard.cancel_verify_attempts < _MAX_CANCEL_REPOST_ATTEMPTS:
                            shard.cancel_verify_attempts += 1
                            need_followup_cancel = True
                if need_followup_cancel:
                    cancel_ev = self._execute_cancel_locked_and_remote(batch, shard, api)
                    cancel_ev.pop("_retry_poll", None)
                    if not cancel_ev.get("skipped") or cancel_ev.get("confirmed"):
                        if event.get("new_candidates") and not cancel_ev.get("new_candidates"):
                            cancel_ev = dict(cancel_ev, new_candidates=event["new_candidates"])
                        return cancel_ev
                return event
            except ApiError as exc:
                now = time.time()
                safe_err = _sanitize_error(exc, extra_tokens=extra_tokens)
                if exc.status in (404, 410):
                    with self._lock:
                        if shard.status in _TERMINAL_STATUSES and not _shard_needs_designs(shard):
                            return {
                                "type": "shard_updated",
                                "batch_id": batch.batch_id,
                                "job_id": shard.job_id,
                                "shard_index": shard.shard_index,
                                "endpoint_url": shard.endpoint_url,
                                "backend_id": shard.backend_id,
                                "status": shard.status,
                                "error": shard.error,
                                "transient": False,
                                "batch_status": batch.status,
                            }
                        if shard.submitting or shard.state_gen != snap_gen:
                            return {
                                "type": "shard_updated",
                                "batch_id": batch.batch_id,
                                "job_id": shard.job_id,
                                "shard_index": shard.shard_index,
                                "endpoint_url": shard.endpoint_url,
                                "backend_id": shard.backend_id,
                                "status": shard.status,
                                "error": shard.error,
                                "transient": True,
                                "ignored": True,
                                "batch_status": batch.status,
                            }
                        if (
                            exc.status == 404
                            and shard.status == "pending"
                            and not shard.submitting
                            and not shard.submitted_to_server
                            and shard.state_gen == snap_gen
                        ):
                            shard.status = "stale"
                            shard.recovered_pending = False
                            shard.error = _sanitize_error(
                                "服务端未找到待提交任务，已标记为过期。",
                                extra_tokens=extra_tokens,
                            )
                            shard.updated_at = now
                            shard.completed_at = now
                            shard.state_gen += 1
                            b_status = batch.status
                            return {
                                "type": "shard_updated",
                                "batch_id": batch.batch_id,
                                "job_id": shard.job_id,
                                "shard_index": shard.shard_index,
                                "endpoint_url": shard.endpoint_url,
                                "backend_id": shard.backend_id,
                                "status": "stale",
                                "error": shard.error,
                                "transient": False,
                                "batch_status": b_status,
                            }
                        if shard.status == "complete" and _shard_needs_designs(shard):
                            shard.status = "stale"
                            shard.error = safe_err
                            shard.updated_at = now
                            if shard.completed_at is None:
                                shard.completed_at = now
                            shard.state_gen += 1
                            b_status = batch.status
                            return {
                                "type": "shard_updated",
                                "batch_id": batch.batch_id,
                                "job_id": shard.job_id,
                                "shard_index": shard.shard_index,
                                "endpoint_url": shard.endpoint_url,
                                "backend_id": shard.backend_id,
                                "status": "stale",
                                "error": shard.error,
                                "transient": False,
                                "batch_status": b_status,
                            }
                        shard.status = "failed"
                        shard.recovered_pending = False
                        shard.error = safe_err
                        shard.updated_at = now
                        shard.completed_at = now
                        shard.state_gen += 1
                        b_status = batch.status
                    return {
                        "type": "shard_failed",
                        "batch_id": batch.batch_id,
                        "job_id": shard.job_id,
                        "shard_index": shard.shard_index,
                        "endpoint_url": shard.endpoint_url,
                        "backend_id": shard.backend_id,
                        "status": "failed",
                        "error": safe_err,
                        "transient": False,
                        "batch_status": b_status,
                    }
                with self._lock:
                    shard.updated_at = now
                    cur_status = shard.status
                    b_status = batch.status
                return {
                    "type": "shard_updated",
                    "batch_id": batch.batch_id,
                    "job_id": shard.job_id,
                    "shard_index": shard.shard_index,
                    "endpoint_url": shard.endpoint_url,
                    "backend_id": shard.backend_id,
                    "status": cur_status,
                    "error": safe_err,
                    "transient": True,
                    "batch_status": b_status,
                }
            except Exception as exc:
                now = time.time()
                safe_err = _sanitize_error(exc, extra_tokens=extra_tokens)
                with self._lock:
                    shard.updated_at = now
                    cur_status = shard.status
                    b_status = batch.status
                return {
                    "type": "shard_updated",
                    "batch_id": batch.batch_id,
                    "job_id": shard.job_id,
                    "shard_index": shard.shard_index,
                    "endpoint_url": shard.endpoint_url,
                    "backend_id": shard.backend_id,
                    "status": cur_status,
                    "error": safe_err,
                    "transient": True,
                    "batch_status": b_status,
                }

        workers = max(1, min(8, len(targets)))
        events: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=workers) as executor:
            future_to_pair = {
                executor.submit(poll_one, batch, shard): (batch, shard)
                for batch, shard in targets
            }
            for fut in as_completed(future_to_pair):
                batch, shard = future_to_pair[fut]
                ev = fut.result()
                events.append(ev)
                persist_err = self._dispatch_on_shard_events(batch, shard, [ev], on_shard_events)
                if persist_err is not None:
                    events.append(persist_err)
        return events

    def cancel_batch_sync(
        self,
        batch_id: str,
        api_resolver: Callable[[str], Optional[ApiClient]],
    ) -> list[dict[str, Any]]:
        """Cancel all active shards in ``batch_id`` safely with honest confirmation status."""
        with self._lock:
            batch = self.batches.get(batch_id)
            if batch is None:
                return []
            local_cancelled: list[JobShard] = []
            in_flight_submitting: list[JobShard] = []
            remote_active: list[JobShard] = []
            now = time.time()
            for shard in batch.shards:
                if shard.status in _TERMINAL_STATUSES:
                    continue
                if (
                    not shard.submitted_to_server
                    and not shard.submitting
                    and not shard.recovered_pending
                    and shard.status == "pending"
                ):
                    shard.cancel_requested = True
                    shard.cancel_confirmed = True
                    shard.status = "cancelled"
                    shard.updated_at = now
                    shard.completed_at = now
                    shard.state_gen += 1
                    local_cancelled.append(shard)
                elif shard.submitting:
                    shard.cancel_requested = True
                    shard.cancel_confirmed = False
                    shard.updated_at = now
                    shard.state_gen += 1
                    in_flight_submitting.append(shard)
                elif shard.status in ("queued", "running") or (
                    shard.status == "pending" and (shard.submitted_to_server or shard.recovered_pending)
                ):
                    shard.cancel_requested = True
                    shard.updated_at = now
                    shard.state_gen += 1
                    remote_active.append(shard)
            b_status_snapshot = batch.status

        events: list[dict[str, Any]] = [
            {
                "type": "shard_updated",
                "batch_id": batch.batch_id,
                "job_id": shard.job_id,
                "shard_index": shard.shard_index,
                "endpoint_url": shard.endpoint_url,
                "backend_id": shard.backend_id,
                "status": "cancelled",
                "cancel_requested": True,
                "cancelled": True,
                "confirmed": True,
                "error": "",
                "batch_status": b_status_snapshot,
            }
            for shard in local_cancelled
        ]
        for shard in in_flight_submitting:
            with self._lock:
                cur_status = shard.status
                is_conf = bool(shard.cancel_confirmed) and cur_status == "cancelled"
                b_status = batch.status
            events.append(
                {
                    "type": "shard_updated",
                    "batch_id": batch.batch_id,
                    "job_id": shard.job_id,
                    "shard_index": shard.shard_index,
                    "endpoint_url": shard.endpoint_url,
                    "backend_id": shard.backend_id,
                    "status": cur_status,
                    "cancel_requested": True,
                    "cancelled": is_conf,
                    "confirmed": is_conf,
                    "error": "",
                    "batch_status": b_status,
                }
            )

        if not remote_active:
            events.sort(key=lambda ev: ev.get("shard_index", 0))
            return events

        def cancel_one(shard: JobShard) -> dict[str, Any]:
            ep_url = _normalize_url(shard.endpoint_url)
            api = api_resolver(ep_url)
            ev = self._execute_cancel_locked_and_remote(batch, shard, api)
            ev.pop("_retry_poll", None)
            return ev

        workers = max(1, min(8, len(remote_active)))
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = [executor.submit(cancel_one, shard) for shard in remote_active]
            events.extend(fut.result() for fut in futures)
        events.sort(key=lambda ev: ev.get("shard_index", 0))
        return events

    def recover_job_sync(
        self,
        api: ApiClient,
        job_id: str,
        input_label: str = "",
    ) -> tuple[BatchRun, JobShard]:
        """Query an existing 32-hex-char job_id from ``api`` and attach or update it."""
        clean_id = str(job_id or "").strip().lower()
        if len(clean_id) != 32 or any(ch not in _HEX_CHARS for ch in clean_id):
            raise ValueError("请输入完整的 32 位任务 ID。")

        extra_tokens = _api_extra_tokens(api)
        with self._lock:
            snap_shard: Optional[JobShard] = None
            snap_gen: Optional[int] = None
            snap_status: Optional[str] = None
            snap_needs_designs = False
            for existing_batch in self.batches.values():
                for existing_shard in existing_batch.shards:
                    if existing_shard.job_id == clean_id:
                        snap_shard = existing_shard
                        snap_gen = existing_shard.state_gen
                        snap_status = existing_shard.status
                        snap_needs_designs = _shard_needs_designs(existing_shard)
                        break
                if snap_shard is not None:
                    break

        result = api.job(clean_id)
        incoming_status = _normalize_server_status(result.get("status") if isinstance(result, dict) else "")
        incoming_is_non_terminal = incoming_status in ("", "pending", "queued", "running")

        with self._lock:
            for existing_batch in self.batches.values():
                for existing_shard in existing_batch.shards:
                    if existing_shard.job_id == clean_id:
                        state_changed = snap_shard is None or existing_shard.state_gen != snap_gen
                        cur_terminal_no_missing = (
                            existing_shard.status in ("complete", "cancelled", "failed")
                            and not _shard_needs_designs(existing_shard)
                        )
                        if state_changed and cur_terminal_no_missing:
                            allow_override = False
                        elif (
                            not state_changed
                            and snap_status in ("complete", "cancelled")
                            and not snap_needs_designs
                            and incoming_is_non_terminal
                        ):
                            allow_override = False
                        else:
                            allow_override = True
                        self._apply_shard_response(
                            existing_batch,
                            existing_shard,
                            result,
                            allow_terminal_override=allow_override,
                            extra_tokens=extra_tokens,
                        )
                        return existing_batch, existing_shard

            self._batch_counter += 1
            batch_number = self._batch_counter
            batch_id = uuid.uuid4().hex
            now = time.time()
            session_id = _sanitize_error(result.get("session_id") or "", extra_tokens=extra_tokens)
            revision = int(result.get("revision") or 0)
            raw_options = result.get("options") if isinstance(result.get("options"), dict) else {}
            options = _sanitize_generation_options(raw_options, include_backend=True, extra_tokens=extra_tokens)
            parsed_designs, design_span = _parse_incoming_designs(result.get("designs"))
            sample_count = int(options.get("samples") or design_span or len(parsed_designs) or 1)
            seed = int(options.get("seed") or 0)
            backend_id = _sanitize_error(
                result.get("backend") or options.get("backend") or "default",
                extra_tokens=extra_tokens,
            ) or "default"
            lineage = sanitize_lineage(result.get("lineage") or {}, extra_tokens=extra_tokens)
            round_number = int(lineage.get("round") or 1)
            ep_url = _normalize_url(api.base_url)
            fingerprint = (
                compute_fingerprint(session_id, revision, options, targets=[(ep_url, backend_id)])
                if session_id
                else ""
            )

            shard = JobShard(
                job_id=clean_id,
                batch_id=batch_id,
                shard_index=0,
                endpoint_url=ep_url,
                backend_id=backend_id,
                session_id=session_id,
                revision=revision,
                sample_count=sample_count,
                seed=seed,
                status="queued",
                created_at=now,
                updated_at=now,
                lineage=lineage,
                submitted_to_server=True,
                expected_designs=max(design_span, sample_count),
            )
            batch = BatchRun(
                batch_id=batch_id,
                batch_number=batch_number,
                label="恢复批次 %d · 第 %d 轮" % (batch_number, round_number),
                input_session_id=session_id,
                input_label=str(input_label or ""),
                input_revision=revision,
                round_number=round_number,
                options=options,
                fingerprint=fingerprint,
                shards=[shard],
                created_at=now,
                input_endpoint_url=ep_url,
            )
            self._apply_shard_response(
                batch,
                shard,
                result,
                allow_terminal_override=True,
                extra_tokens=extra_tokens,
            )
            self.batches[batch_id] = batch
            return batch, shard

    def load_batches(self, batch_dicts: list[dict[str, Any]]) -> None:
        with self._lock:
            for raw in batch_dicts or []:
                batch = BatchRun.from_dict(raw)
                for shard in batch.shards:
                    shard.submitting = False
                    shard.cancel_in_flight = False
                    shard.recovered_pending = shard.status == "pending"
                if batch.batch_id not in self.batches:
                    self.batches[batch.batch_id] = batch
                if batch.batch_number > self._batch_counter:
                    self._batch_counter = batch.batch_number

    def export_batches(self, include_cifs: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            return [batch.to_dict(include_cifs=include_cifs) for batch in self.batches.values()]

    def active_summary(self) -> dict[str, Any]:
        with self._lock:
            active_batches = 0
            active_shards = 0
            queued_shards = 0
            running_shards = 0
            fetching_shards = 0
            completed_samples = 0
            total_samples = 0
            oldest_elapsed = 0.0
            busy_backends: dict[str, int] = {}
            busy_targets: dict[str, int] = {}

            for batch in self.batches.values():
                if not batch.is_active:
                    continue
                active_batches += 1
                completed_samples += batch.completed_samples
                total_samples += batch.total_samples
                oldest_elapsed = max(oldest_elapsed, batch.elapsed_seconds)
                for shard in batch.shards:
                    if not _shard_is_active(shard):
                        continue
                    active_shards += 1
                    if shard.status == "running":
                        running_shards += 1
                    elif shard.status in ("pending", "queued") or shard.submitting:
                        queued_shards += 1
                    elif _shard_needs_designs(shard):
                        fetching_shards += 1
                    busy_backends[shard.backend_id] = busy_backends.get(shard.backend_id, 0) + 1
                    target_key = "%s::%s" % (shard.endpoint_url, shard.backend_id)
                    busy_targets[target_key] = busy_targets.get(target_key, 0) + 1

            return {
                "active_batches": active_batches,
                "active_shards": active_shards,
                "queued_shards": queued_shards,
                "running_shards": running_shards,
                "fetching_shards": fetching_shards,
                "completed_samples": completed_samples,
                "total_samples": total_samples,
                "elapsed_seconds": oldest_elapsed,
                "busy_backends": busy_backends,
                "busy_targets": busy_targets,
            }
