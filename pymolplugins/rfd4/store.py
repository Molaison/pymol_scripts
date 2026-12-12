"""Pure-Python persistence, revision timeline, preset, and cache layer for RFD4.

This module intentionally uses only the Python 3.9+ standard library so it can
be tested and reused independently of PyMOL and Qt. Authentication tokens and
secrets are never stored here; they are managed exclusively by ``credentials.py``.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any, Callable, Iterable, Iterator, Optional

from .client import redact_secrets

if os.name == "nt":
    import msvcrt
else:
    import fcntl


DEFAULT_BASE_DIR = Path.home() / ".pymol" / "rfd4_cache"

GENERATION_OPTION_KEYS = (
    "thinking",
    "samples",
    "seed",
    "backbone_k",
    "latent_k",
    "partial_diffusion",
    "partial_diffusion_percent",
    "trajectory_stride",
)

BATCH_GENERATION_OPTION_KEYS = ("backend",) + GENERATION_OPTION_KEYS

CONDITION_RULE_KEYS = (
    "condition",
    "key",
    "label",
    "value",
    "chain",
    "scope",
    "count",
    "atom_indices",
    "enabled",
)

_MAX_REDACTED_TEXT_LEN = 240

_WINDOWS_RESERVED_NAMES = frozenset({
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
})

_SECRET_KEY_TOKENS = frozenset({
    "token",
    "tokens",
    "secret",
    "secrets",
    "password",
    "passwd",
    "pwd",
    "passphrase",
    "authorization",
    "cookie",
    "cookies",
    "apikey",
    "auth",
    "credential",
    "credentials",
    "bearer",
    "jwt",
})

_SECRET_KEY_COMPOUNDS = (
    "api_key",
    "apikey",
    "access_token",
    "auth_token",
    "refresh_token",
    "id_token",
    "secret_key",
    "access_key",
    "private_key",
    "client_secret",
    "set_cookie",
    "session_cookie",
    "auth_header",
)

_SECRET_KEY_COLLAPSED = tuple(
    dict.fromkeys([
        *(c.replace("_", "") for c in _SECRET_KEY_COMPOUNDS),
        "token",
        "secret",
        "password",
        "passwd",
        "authorization",
        "cookie",
        "credential",
        "credentials",
        "bearer",
        "jwt",
    ])
)

_AUTH_HEADER_RE = re.compile(
    r"(?i)\b(Authorization)\s*:\s*(?:(?:Bearer|Basic|Token)\s+)?[^\s,;\"'\r\n]+"
)
_SCHEME_TOKEN_RE = re.compile(
    r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+"
)
_KV_SECRET_RE = re.compile(
    r"(?i)\b((?:access_|refresh_|auth_|id_)?token|api[._-]?key|apikey|client_?secret|secret|password|passwd|private[._-]?key|access[._-]?key|set[-_]?cookie|session_?cookie|cookie|credentials?)\s*([=:])\s*[^\s&;,\"'\r\n]+"
)

_CONDITION_LABELS = {
    "sequence": "序列约束",
    "coordinate": "坐标约束",
    "index": "取消索引约束",
    "hotspot": "热点",
    "index_group": "索引分组",
    "coordinate_group": "坐标分组",
    "chain_centroid": "链质心",
    "centroid": "链质心",
    "cath": "CATH 折叠类别",
    "cath_label": "CATH 折叠类别",
    "cath_fold": "CATH 折叠类别",
    "rasa": "相对溶剂可及面积",
    "salt_bridge": "盐桥",
    "saltbridge": "盐桥",
    "metal_coordination": "金属配位",
    "metal_coord": "金属配位",
    "secondary_structure": "二级结构",
    "nucleic_acid_secondary_structure": "核酸二级结构",
    "na_ss_state": "核酸二级结构",
    "internal_coordinate": "内部坐标",
    "internal_coords": "内部坐标",
    "hbond": "氢键",
    "pistack": "π–π 堆积",
    "pication": "阳离子–π 相互作用",
    "hydrophobic": "疏水相互作用",
    "restraints": "距离约束",
}

_OPERATION_LABELS = {
    "open": "已打开结构",
    "restore": "已恢复会话",
    "fork": "已分叉为新输入",
    "undo": "已撤销",
    "conditions/reset": "已重置全部条件",
    "segments": "已插入可变片段",
    "segments/realize": "已展开可变片段",
    "segments/collapse": "已折叠可变片段",
    "delete": "已删除所选原子",
    "reset-residue-ids": "已重编号残基",
    "charges": "已调整电荷",
    "protonate": "已质子化",
    "chains": "已分配链",
    "bonds": "已编辑键",
    "bonds/infer-ccd": "已从 CCD 推断键",
    "distance-restraints": "已更新距离约束",
    "internal-coords": "已更新内部坐标约束",
    "internal-coords/clear-targets": "已清除内部坐标目标",
    "combine": "已合并会话结构",
}


# ---------------------------------------------------------------------------
# Internal atomic I/O & normalization helpers
# ---------------------------------------------------------------------------


def _normalize_url(url: str) -> str:
    return str(url or "").strip().rstrip("/")


def _endpoint_key(url: str) -> str:
    return hashlib.sha256(_normalize_url(url).encode("utf-8")).hexdigest()[:16]


def _condition_label(key: str) -> str:
    return _CONDITION_LABELS.get(str(key), str(key))


def _valid_vec3(value: Any) -> Optional[list[float]]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    coords: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item):
            return None
        coords.append(round(float(item), 4))
    return coords


def _fmt_float(value: float) -> str:
    if abs(value - round(value, 1)) < 1e-6:
        return f"{value:.1f}"
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _fmt_vec3(coords: list[float]) -> str:
    return "[" + ", ".join(_fmt_float(float(v)) for v in coords) + "]"


def _redact_sensitive_text(
    text: str,
    max_len: int = _MAX_REDACTED_TEXT_LEN,
    extra_tokens: Iterable[str] = (),
) -> str:
    """Redact credentials/tokens from arbitrary text and cap length."""
    if text is None:
        return ""
    cleaned = redact_secrets(str(text), extra_tokens=extra_tokens)
    cleaned = _AUTH_HEADER_RE.sub(r"\1: [REDACTED]", cleaned)
    cleaned = _SCHEME_TOKEN_RE.sub(r"\1 [REDACTED]", cleaned)
    cleaned = _KV_SECRET_RE.sub(r"\1\2[REDACTED]", cleaned)
    if max_len > 0 and len(cleaned) > max_len:
        if max_len > 3:
            cleaned = cleaned[: max_len - 3] + "..."
        else:
            cleaned = cleaned[:max_len]
    return cleaned


def _is_secret_key(key: Any) -> bool:
    raw = str(key or "").strip()
    if not raw:
        return False
    snake = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", raw).lower()
    normalized = re.sub(r"[^a-z0-9]+", "_", snake).strip("_")
    if not normalized:
        return False
    parts = normalized.split("_")
    if any(part in _SECRET_KEY_TOKENS for part in parts):
        return True
    if any(compound in normalized for compound in _SECRET_KEY_COMPOUNDS):
        return True
    collapsed = normalized.replace("_", "")
    return any(frag in collapsed for frag in _SECRET_KEY_COLLAPSED)


def _strip_secret_keys(obj: Any, extra_tokens: Iterable[str] = ()) -> Any:
    """Recursively drop secret-like dict keys and redact all string values."""
    if obj is None or isinstance(obj, (bool, int)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, str):
        return _redact_sensitive_text(obj, extra_tokens=extra_tokens)
    if isinstance(obj, (list, tuple)):
        return [_strip_secret_keys(item, extra_tokens=extra_tokens) for item in obj]
    if isinstance(obj, dict):
        return {
            _redact_sensitive_text(str(k), extra_tokens=extra_tokens): _strip_secret_keys(
                v, extra_tokens=extra_tokens
            )
            for k, v in obj.items()
            if not _is_secret_key(k)
        }
    return _redact_sensitive_text(str(obj), extra_tokens=extra_tokens)


def sanitize_error_text(
    raw: Any,
    max_len: int = _MAX_REDACTED_TEXT_LEN,
    extra_tokens: Iterable[str] = (),
) -> str:
    """Strip secret keys from structured errors, redact tokens/patterns, and cap length."""
    if raw is None or raw == "":
        return ""
    if isinstance(raw, (dict, list, tuple)):
        cleaned = _strip_secret_keys(raw, extra_tokens=extra_tokens)
        if not cleaned:
            return ""
        text = json.dumps(cleaned, ensure_ascii=False, sort_keys=True)
    else:
        text = str(raw)
    return _redact_sensitive_text(text, max_len=max_len, extra_tokens=extra_tokens)


def sanitize_warnings(raw: Any, extra_tokens: Iterable[str] = ()) -> list[str]:
    """Sanitize a warning list by stripping nested secret keys and redacting tokens."""
    if not isinstance(raw, (list, tuple)):
        return []
    result: list[str] = []
    for item in raw:
        if item is None:
            continue
        cleaned = _strip_secret_keys(item, extra_tokens=extra_tokens)
        if isinstance(cleaned, str):
            text = cleaned
        elif isinstance(cleaned, dict):
            if not cleaned:
                continue
            if len(cleaned) == 1 and isinstance(cleaned.get("message"), str):
                text = cleaned["message"]
            else:
                text = _redact_sensitive_text(
                    json.dumps(cleaned, ensure_ascii=False, sort_keys=True),
                    extra_tokens=extra_tokens,
                )
        elif isinstance(cleaned, list):
            if not cleaned:
                continue
            text = _redact_sensitive_text(
                json.dumps(cleaned, ensure_ascii=False, sort_keys=True),
                extra_tokens=extra_tokens,
            )
        else:
            text = _redact_sensitive_text(str(cleaned), extra_tokens=extra_tokens)
        if text:
            result.append(text)
    return result


def _opt_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    return None


def _opt_float(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(value):
        return float(value)
    return None


def _opt_bool(value: Any) -> Optional[bool]:
    return value if isinstance(value, bool) else None


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    return str(value)


@contextmanager
def _file_lock(
    lock_path: Path,
    timeout: float = 5.0,
    poll_interval: float = 0.02,
) -> Iterator[None]:
    """Cross-platform advisory file lock using msvcrt on Windows and fcntl on POSIX."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR)
    locked = False
    deadline = time.monotonic() + max(0.0, float(timeout))
    try:
        if os.name == "nt":
            if os.fstat(fd).st_size == 0:
                try:
                    os.write(fd, b"0")
                except OSError:
                    pass
            while True:
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out acquiring file lock: {lock_path}")
                    time.sleep(poll_interval)
        else:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN):
                        raise
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out acquiring file lock: {lock_path}")
                    time.sleep(poll_interval)
        yield
    finally:
        if locked:
            try:
                if os.name == "nt":
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        try:
            os.close(fd)
        except OSError:
            pass


def _atomic_write_bytes(path: Path, data: bytes, prefix: str = ".rfd4-") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=prefix)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            try:
                os.fsync(stream.fileno())
            except OSError:
                pass
        for attempt in range(5):
            try:
                os.replace(tmp_name, path)
                break
            except PermissionError:
                if os.name != "nt" or attempt == 4:
                    raise
                time.sleep(0.01 * (attempt + 1))
    except Exception:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise
    return path


def _atomic_write_text(path: Path, text: str, prefix: str = ".rfd4-") -> Path:
    return _atomic_write_bytes(path, text.encode("utf-8"), prefix=prefix)


def _atomic_write_json(path: Path, payload: Any, prefix: str = ".rfd4-") -> Path:
    encoded = json.dumps(_json_safe(payload), ensure_ascii=False, indent=2, allow_nan=False)
    return _atomic_write_text(path, encoded, prefix=prefix)


def _safe_read_json(path: Path, default: Any) -> Any:
    try:
        if not path.is_file():
            return default
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, TypeError):
        return default


def _safe_file_token(value: str) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        raise ValueError("标识符不能为空。")
    if (
        re.fullmatch(r"[A-Za-z0-9_-]{1,128}", cleaned)
        and cleaned.lower() not in _WINDOWS_RESERVED_NAMES
    ):
        return cleaned
    sanitized = re.sub(r"[^A-Za-z0-9_-]+", "_", cleaned).strip("_")[:48]
    digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:12]
    if sanitized and sanitized.lower() not in _WINDOWS_RESERVED_NAMES:
        return f"{sanitized}_{digest}"
    return f"id_{digest}"


def _strip_secrets(mapping: dict[str, Any]) -> dict[str, Any]:
    return {
        str(k): v
        for k, v in mapping.items()
        if not _is_secret_key(k)
    }


# ---------------------------------------------------------------------------
# 1. Human-Readable Edit Description & Diff Helpers
# ---------------------------------------------------------------------------


def _empty_snapshot() -> dict[str, Any]:
    return {
        "annotations": {},
        "condition_counts": {},
        "centroids": {},
        "centroid_digests": {},
        "groups": {},
        "segments": [],
        "restraints_count": 0,
        "restraints_digest": "",
    }


def _member_digest(obj: Any) -> str:
    encoded = json.dumps(_json_safe(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:12]


def _sorted_atom_indices(raw: Any) -> Optional[list[int]]:
    if not isinstance(raw, (list, tuple)):
        return None
    indices: list[int] = []
    for item in raw:
        val = _opt_int(item)
        if val is not None:
            indices.append(val)
    return sorted(set(indices))


def _combine_digests(digests: list[str]) -> str:
    cleaned = [d for d in digests if d]
    if not cleaned:
        return ""
    if len(cleaned) == 1:
        return cleaned[0]
    return _member_digest(sorted(cleaned))


def _normalize_restraint_entry(item: Any) -> Any:
    if isinstance(item, dict):
        norm: dict[str, Any] = {}
        pair_raw = None
        if isinstance(item.get("pair"), (list, tuple)):
            pair_raw = list(item["pair"])
        elif "atom_a" in item or "atom_b" in item:
            pair_raw = [item.get("atom_a"), item.get("atom_b")]
        elif "a" in item and "b" in item:
            pair_raw = [item.get("a"), item.get("b")]
        elif "i" in item and "j" in item:
            pair_raw = [item.get("i"), item.get("j")]
        elif "source" in item or "target" in item:
            pair_raw = [item.get("source"), item.get("target")]
        elif isinstance(item.get("atoms"), (list, tuple)):
            pair_raw = list(item["atoms"])
        elif isinstance(item.get("atom_indices"), (list, tuple)):
            pair_raw = list(item["atom_indices"])
        elif isinstance(item.get("indices"), (list, tuple)):
            pair_raw = list(item["indices"])

        if pair_raw is not None:
            pair_safe = [_json_safe(v) for v in pair_raw]
            pair_safe.sort(key=lambda v: json.dumps(v, sort_keys=True, ensure_ascii=False))
            norm["pair"] = pair_safe

        for key, value in item.items():
            if key in ("pair", "atom_a", "atom_b", "a", "b", "i", "j", "source", "target", "atoms", "atom_indices", "indices"):
                continue
            if _is_secret_key(key):
                continue
            fval = _opt_float(value)
            if fval is not None:
                norm[str(key)] = round(fval, 4)
            elif value is None or isinstance(value, (bool, int, str)):
                norm[str(key)] = value
            else:
                norm[str(key)] = _json_safe(value)
        return norm
    if isinstance(item, (list, tuple)):
        safe_items = [_json_safe(v) for v in item]
        safe_items.sort(key=lambda v: json.dumps(v, sort_keys=True, ensure_ascii=False))
        return safe_items
    return _json_safe(item)


def extract_condition_snapshot(view: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Extract a compact, comparable summary of active conditions from a server view."""
    if not isinstance(view, dict):
        return _empty_snapshot()
    structure = view.get("structure")
    if not isinstance(structure, dict):
        structure = {}

    annotations: dict[str, list[dict[str, Any]]] = {}
    raw_entries: list[Any] = [
        *(view.get("annotations") or ()),
        *(structure.get("annotations") or ()),
        *(structure.get("condition_details") or ()),
    ]
    raw_summaries = structure.get("condition_summaries")
    if isinstance(raw_summaries, dict):
        for s_name, s_entry in raw_summaries.items():
            if isinstance(s_entry, dict):
                raw_entries.append({"name": str(s_name), **s_entry})

    for entry in raw_entries:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name or name in annotations:
            continue
        items: list[dict[str, Any]] = []
        values = entry.get("values")
        if isinstance(values, list) and values:
            for item in values:
                if not isinstance(item, dict):
                    continue
                sorted_indices = _sorted_atom_indices(item.get("atom_indices"))
                atom_indices_count = len(sorted_indices) if sorted_indices is not None else 0
                raw_count = item.get("count", entry.get("count", atom_indices_count))
                count = int(raw_count) if isinstance(raw_count, (int, float)) and not isinstance(raw_count, bool) else 0
                digest = _member_digest(sorted_indices) if sorted_indices is not None else ""
                items.append({
                    "value": _json_safe(item.get("value")),
                    "count": count,
                    "atom_indices_count": atom_indices_count,
                    "digest": digest,
                })
        else:
            sorted_indices = _sorted_atom_indices(entry.get("atom_indices"))
            atom_indices_count = len(sorted_indices) if sorted_indices is not None else 0
            raw_count = entry.get("count", atom_indices_count)
            count = int(raw_count) if isinstance(raw_count, (int, float)) and not isinstance(raw_count, bool) else 0
            if count or atom_indices_count:
                digest = _member_digest(sorted_indices) if sorted_indices is not None else ""
                items.append({
                    "value": _json_safe(entry.get("value", True)),
                    "count": count,
                    "atom_indices_count": atom_indices_count,
                    "digest": digest,
                })
        items.sort(key=lambda row: (json.dumps(row.get("value"), sort_keys=True, ensure_ascii=False), str(row.get("digest", ""))))
        annotations[name] = items

    condition_counts: dict[str, int] = {}
    raw_counts = structure.get("condition_counts")
    if isinstance(raw_counts, dict):
        for key, value in raw_counts.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                condition_counts[str(key)] = int(value)

    editors = structure.get("condition_editors")
    if not isinstance(editors, dict):
        editors = {}

    centroids: dict[str, dict[str, list[float]]] = {}
    centroid_digests: dict[str, dict[str, str]] = {}
    raw_centroids = editors.get("centroids")
    if isinstance(raw_centroids, dict):
        for key, rows in raw_centroids.items():
            if not isinstance(rows, list):
                continue
            chain_targets: dict[str, list[float]] = {}
            chain_digests: dict[str, str] = {}
            for row in rows:
                if not isinstance(row, dict):
                    continue
                chain = row.get("chain")
                target = _valid_vec3(row.get("target"))
                if chain is not None and target is not None:
                    chain_str = str(chain)
                    chain_targets[chain_str] = target
                    digest_payload: dict[str, Any] = {"chain": chain_str, "target": target}
                    sorted_indices = _sorted_atom_indices(row.get("atom_indices"))
                    if sorted_indices is not None:
                        digest_payload["atom_indices"] = sorted_indices
                    chain_digests[chain_str] = _member_digest(digest_payload)
            if chain_targets:
                centroids[str(key)] = dict(sorted(chain_targets.items()))
                centroid_digests[str(key)] = dict(sorted(chain_digests.items()))

    groups: dict[str, list[dict[str, Any]]] = {}
    raw_groups = editors.get("groups")
    if isinstance(raw_groups, dict):
        for key, rows in raw_groups.items():
            if not isinstance(rows, list):
                continue
            ann_digest_by_val: dict[str, str] = {}
            for ann_item in annotations.get(str(key), ()):
                ann_d = str(ann_item.get("digest") or "")
                if ann_d:
                    vkey = json.dumps(ann_item.get("value"), sort_keys=True, ensure_ascii=False)
                    ann_digest_by_val[vkey] = ann_d
            parsed_groups: list[dict[str, Any]] = []
            for row in rows:
                if not isinstance(row, dict) or "id" not in row:
                    continue
                raw_cnt = row.get("count", 0)
                cnt = int(raw_cnt) if isinstance(raw_cnt, (int, float)) and not isinstance(raw_cnt, bool) else 0
                gid_safe = _json_safe(row["id"])
                sorted_indices = _sorted_atom_indices(row.get("atom_indices"))
                if sorted_indices is not None:
                    digest = _member_digest(sorted_indices)
                else:
                    vkey = json.dumps(gid_safe, sort_keys=True, ensure_ascii=False)
                    digest = ann_digest_by_val.get(vkey, "")
                parsed_groups.append({"id": gid_safe, "count": cnt, "digest": digest})
            if parsed_groups:
                parsed_groups.sort(key=lambda g: (str(type(g["id"]).__name__), str(g["id"])))
                groups[str(key)] = parsed_groups

    segments: list[dict[str, Any]] = []
    for chain in structure.get("sequence") or ():
        if not isinstance(chain, dict):
            continue
        chain_id = str(chain.get("chain_id", ""))
        for item in chain.get("items") or ():
            if not isinstance(item, dict) or item.get("kind") != "segment":
                continue
            segments.append({
                "chain_id": chain_id,
                "minimum": int(item.get("minimum", 0) or 0),
                "maximum": int(item.get("maximum", 0) or 0),
                "realized_length": item.get("realized_length"),
            })

    raw_restraints = editors.get("restraints")
    restraints_digest = ""
    if isinstance(raw_restraints, (list, tuple)):
        restraints_count = len(raw_restraints)
        if raw_restraints:
            normalized_restraints = [_normalize_restraint_entry(item) for item in raw_restraints]
            normalized_restraints.sort(key=lambda r: json.dumps(r, sort_keys=True, ensure_ascii=False))
            restraints_digest = _member_digest(normalized_restraints)
    else:
        restraints_count = int(condition_counts.get("restraints", 0) or 0)

    return {
        "annotations": annotations,
        "condition_counts": condition_counts,
        "centroids": centroids,
        "centroid_digests": centroid_digests,
        "groups": groups,
        "segments": segments,
        "restraints_count": restraints_count,
        "restraints_digest": restraints_digest,
    }


def _value_display(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        vec = _valid_vec3(value)
        return _fmt_vec3(vec) if vec is not None else "[" + ", ".join(str(v) for v in value) + "]"
    return str(value)


def _is_mask_annotation(before_items: list[dict[str, Any]], after_items: list[dict[str, Any]]) -> bool:
    combined = [*before_items, *after_items]
    if not combined:
        return True
    return all(item.get("value") is None or isinstance(item.get("value"), bool) for item in combined)


def _annotation_total(items: list[dict[str, Any]]) -> int:
    return sum(int(item.get("count", 0) or 0) for item in items)


def _annotation_digest(items: list[dict[str, Any]]) -> str:
    return _combine_digests([str(item.get("digest") or "") for item in items])


def _diff_annotations_and_counts(before: dict[str, Any], after: dict[str, Any], skip_keys: set[str]) -> list[str]:
    lines: list[str] = []
    b_ann = before.get("annotations") or {}
    a_ann = after.get("annotations") or {}
    b_cnt = before.get("condition_counts") or {}
    a_cnt = after.get("condition_counts") or {}

    all_keys = sorted((set(b_ann) | set(a_ann) | set(b_cnt) | set(a_cnt)) - skip_keys)
    for key in all_keys:
        label = _condition_label(key)
        b_items = b_ann.get(key) or []
        a_items = a_ann.get(key) or []
        if (b_items or a_items) and not _is_mask_annotation(b_items, a_items):
            b_map: dict[str, tuple[Any, int, list[str]]] = {}
            a_map: dict[str, tuple[Any, int, list[str]]] = {}
            for item in b_items:
                val = item.get("value")
                vkey = json.dumps(val, sort_keys=True, ensure_ascii=False)
                prev_cnt, prev_digests = (b_map[vkey][1], b_map[vkey][2]) if vkey in b_map else (0, [])
                d = str(item.get("digest") or "")
                b_map[vkey] = (val, prev_cnt + int(item.get("count", 0) or 0), [*prev_digests, *([d] if d else [])])
            for item in a_items:
                val = item.get("value")
                vkey = json.dumps(val, sort_keys=True, ensure_ascii=False)
                prev_cnt, prev_digests = (a_map[vkey][1], a_map[vkey][2]) if vkey in a_map else (0, [])
                d = str(item.get("digest") or "")
                a_map[vkey] = (val, prev_cnt + int(item.get("count", 0) or 0), [*prev_digests, *([d] if d else [])])
            for vkey in sorted(set(b_map) | set(a_map)):
                val = a_map[vkey][0] if vkey in a_map else b_map[vkey][0]
                bc = b_map[vkey][1] if vkey in b_map else 0
                ac = a_map[vkey][1] if vkey in a_map else 0
                bd = _combine_digests(b_map[vkey][2]) if vkey in b_map else ""
                ad = _combine_digests(a_map[vkey][2]) if vkey in a_map else ""
                if bc != ac:
                    lines.append(f"{label}: {_value_display(val)} {ac - bc:+d} 原子")
                elif bd != ad and (bd or ad):
                    lines.append(f"变更：{label} {_value_display(val)}（选区变化，{ac} 项）")
        else:
            bc = _annotation_total(b_items) if b_items else int(b_cnt.get(key, 0) or 0)
            ac = _annotation_total(a_items) if a_items else int(a_cnt.get(key, 0) or 0)
            bd = _annotation_digest(b_items)
            ad = _annotation_digest(a_items)
            if bc != ac:
                lines.append(f"{label}: {ac - bc:+d} 原子 ({bc} → {ac})")
            elif bd != ad and (bd or ad):
                lines.append(f"变更：{label}（选区变化，{ac} 项）")
    return lines


def _diff_centroids(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    b_all = before.get("centroids") or {}
    a_all = after.get("centroids") or {}
    b_dig_all = before.get("centroid_digests") or {}
    a_dig_all = after.get("centroid_digests") or {}
    for key in sorted(set(b_all) | set(a_all)):
        label = _condition_label(key)
        b_map = b_all.get(key) or {}
        a_map = a_all.get(key) or {}
        b_dig_map = b_dig_all.get(key) or {}
        a_dig_map = a_dig_all.get(key) or {}
        for chain in sorted(set(b_map) | set(a_map)):
            b_xyz = b_map.get(chain)
            a_xyz = a_map.get(chain)
            if b_xyz == a_xyz:
                bd = str(b_dig_map.get(chain) or "")
                ad = str(a_dig_map.get(chain) or "")
                if b_xyz is not None and bd != ad and (bd or ad):
                    lines.append(f"变更：{label} {chain}（选区变化，1 项）")
                continue
            if b_xyz is None and a_xyz is not None:
                lines.append(f"{label} {chain}: 设置 {_fmt_vec3(a_xyz)}")
            elif b_xyz is not None and a_xyz is None:
                lines.append(f"{label} {chain}: 已清除")
            else:
                lines.append(f"{label} {chain}: 更新 {_fmt_vec3(b_xyz)} → {_fmt_vec3(a_xyz)}")
    return lines


def _diff_groups(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    b_all = before.get("groups") or {}
    a_all = after.get("groups") or {}
    for key in sorted(set(b_all) | set(a_all)):
        label = _condition_label(key)
        b_map = {
            str(g["id"]): (int(g.get("count", 0) or 0), str(g.get("digest") or ""))
            for g in (b_all.get(key) or ())
        }
        a_map = {
            str(g["id"]): (int(g.get("count", 0) or 0), str(g.get("digest") or ""))
            for g in (a_all.get(key) or ())
        }
        for gid in sorted(set(b_map) | set(a_map)):
            b_entry = b_map.get(gid)
            a_entry = a_map.get(gid)
            bc = b_entry[0] if b_entry is not None else None
            ac = a_entry[0] if a_entry is not None else None
            bd = b_entry[1] if b_entry is not None else ""
            ad = a_entry[1] if a_entry is not None else ""
            if bc == ac:
                if bc is not None and bd != ad and (bd or ad):
                    lines.append(f"变更：{label} 组 {gid}（选区变化，{ac} 项）")
                continue
            if bc is None and ac is not None:
                lines.append(f"{label} 组 {gid}: 新增 ({ac} 原子)")
            elif bc is not None and ac is None:
                lines.append(f"{label} 组 {gid}: 删除 (-{bc} 原子)")
            else:
                assert bc is not None and ac is not None
                lines.append(f"{label} 组 {gid}: {ac - bc:+d} 原子 ({bc} → {ac})")
    return lines


def _diff_segments(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    b_segs = before.get("segments") or []
    a_segs = after.get("segments") or []
    if b_segs == a_segs:
        return []
    delta = len(a_segs) - len(b_segs)
    if delta > 0:
        if delta == 1:
            newest = a_segs[-1]
            return [f"可变片段: 新增链 {newest.get('chain_id', '')} ({newest.get('minimum', 0)}–{newest.get('maximum', 0)} 残基)"]
        return [f"可变片段: +{delta} 段"]
    if delta < 0:
        return [f"可变片段: {delta} 段"]
    b_realized = sum(1 for seg in b_segs if seg.get("realized_length"))
    a_realized = sum(1 for seg in a_segs if seg.get("realized_length"))
    if a_realized > b_realized:
        return [f"可变片段: 已展开 ({a_realized} 段)"]
    if a_realized < b_realized:
        return ["可变片段: 已折叠"]
    return [f"可变片段: 已更新 ({len(a_segs)} 段)"]


def diff_snapshots(before: Optional[dict[str, Any]], after: Optional[dict[str, Any]]) -> list[str]:
    """Return concise Chinese bullet lines describing condition changes between snapshots."""
    b = before if isinstance(before, dict) else _empty_snapshot()
    a = after if isinstance(after, dict) else _empty_snapshot()

    centroid_keys = set((b.get("centroids") or {}).keys()) | set((a.get("centroids") or {}).keys())
    group_keys = set((b.get("groups") or {}).keys()) | set((a.get("groups") or {}).keys())
    skip_keys = centroid_keys | group_keys | {"restraints"}

    lines: list[str] = []
    lines.extend(_diff_annotations_and_counts(b, a, skip_keys))
    lines.extend(_diff_centroids(b, a))
    lines.extend(_diff_groups(b, a))
    lines.extend(_diff_segments(b, a))

    b_restraints = int(b.get("restraints_count", 0) or 0)
    a_restraints = int(a.get("restraints_count", 0) or 0)
    b_restraints_digest = str(b.get("restraints_digest") or "")
    a_restraints_digest = str(a.get("restraints_digest") or "")
    if b_restraints != a_restraints:
        lines.append(f"距离约束: {a_restraints - b_restraints:+d}")
    elif a_restraints > 0 and b_restraints_digest != a_restraints_digest and (b_restraints_digest or a_restraints_digest):
        lines.append(f"变更：距离约束（选区变化，{a_restraints} 项）")

    return lines if lines else ["无条件变化"]


def _condition_count_in_snapshot(snapshot: dict[str, Any], key: str) -> int:
    items = (snapshot.get("annotations") or {}).get(key)
    if items:
        return _annotation_total(items)
    return int((snapshot.get("condition_counts") or {}).get(key, 0) or 0)


def _describe_edit_delta_from_snapshots(
    operation: str,
    payload: Optional[dict[str, Any]],
    before_revision: Optional[int],
    after_revision: Optional[int],
    before_snapshot: Optional[dict[str, Any]],
    after_snapshot: dict[str, Any],
    before_atom_count: Optional[int] = None,
    after_atom_count: Optional[int] = None,
    after_name: str = "",
) -> str:
    op = str(operation or "edit")
    data = payload if isinstance(payload, dict) else {}

    if op == "conditions":
        cond = str(data.get("condition") or "")
        label = _condition_label(cond) if cond else "条件"
        enabled = data.get("enabled", True)
        if enabled:
            effective = 0
            if cond and before_snapshot is not None:
                effective = abs(
                    _condition_count_in_snapshot(after_snapshot, cond)
                    - _condition_count_in_snapshot(before_snapshot, cond)
                )
            if not effective and isinstance(data.get("atom_indices"), (list, tuple)):
                effective = len(data["atom_indices"])
            val = data.get("value")
            val_part = ""
            if val is not None and not isinstance(val, bool):
                val_part = f"={_value_display(val)}"
            count_part = f" ({effective} 原子)" if effective else ""
            action = f"已启用 {label}{val_part}{count_part}"
        else:
            action = f"已清除 {label}"
    elif op == "centroids":
        cond = str(data.get("condition") or "chain_centroid")
        label = _condition_label(cond)
        chain = str(data.get("chain") or "")
        target = f"{label} {chain}".strip()
        val = data.get("value")
        if val is None:
            action = f"已清除 {target}"
        else:
            vec = _valid_vec3(val)
            action = f"已设置 {target} {_fmt_vec3(vec) if vec is not None else val}"
    elif op == "groups":
        cond = str(data.get("condition") or "")
        label = _condition_label(cond) if cond else "分组"
        act = str(data.get("action") or "")
        gid = data.get("group_id")
        if act == "new":
            action = f"已新建 {label}"
        elif act == "add":
            action = f"已加入 {label}" + (f" 组 {gid}" if gid is not None else "")
        elif act == "remove":
            action = f"已移出 {label}"
        elif act == "delete":
            action = f"已删除 {label}" + (f" 组 {gid}" if gid is not None else "")
        else:
            action = f"已更新 {label}"
    elif op == "undo":
        action = "已撤销"
    elif op == "distance-restraints":
        if data.get("action") == "remove":
            action = "已删除距离约束"
        else:
            dist = data.get("distance")
            action = f"已设置距离约束 ({dist} Å)" if dist is not None else "已设置距离约束"
    elif op == "segments":
        mn, mx = data.get("minimum"), data.get("maximum")
        if mn is not None and mx is not None:
            action = f"已插入可变片段 ({mn}–{mx} 残基)"
        else:
            action = "已插入可变片段"
    elif op == "delete":
        removed = 0
        if before_atom_count is not None and after_atom_count is not None and before_atom_count > after_atom_count:
            removed = before_atom_count - after_atom_count
        elif isinstance(data.get("atom_indices"), (list, tuple)):
            removed = len(data["atom_indices"])
        action = f"已删除 {removed} 原子" if removed else "已删除所选原子"
    elif op == "internal-coords":
        action = "已启用 内部坐标约束" if data.get("enabled", True) else "已清除 内部坐标约束"
    elif op in ("open", "restore", "fork"):
        base = _OPERATION_LABELS[op]
        name = str(data.get("label") or after_name or "").strip()
        action = f"{base} {name}".strip()
    elif op in _OPERATION_LABELS:
        action = _OPERATION_LABELS[op]
    else:
        if before_snapshot is not None:
            diff_lines = diff_snapshots(before_snapshot, after_snapshot)
            action = diff_lines[0] if diff_lines and diff_lines[0] != "无条件变化" else f"已执行 {op}"
        else:
            action = f"已执行 {op}"

    if before_revision is not None and after_revision is not None and before_revision != after_revision:
        return f"{action} · r{before_revision} → r{after_revision}"
    if after_revision is not None:
        return f"{action} · r{after_revision}"
    return action


def describe_edit_delta(
    operation: str,
    payload: Optional[dict[str, Any]],
    before_view: Optional[dict[str, Any]],
    after_view: dict[str, Any],
) -> str:
    """Create a single crisp Chinese one-liner for feedback toasts and the revision timeline."""
    before_rev = before_view.get("revision") if isinstance(before_view, dict) else None
    after_rev = after_view.get("revision") if isinstance(after_view, dict) else None
    before_snap = extract_condition_snapshot(before_view) if isinstance(before_view, dict) else None
    after_snap = extract_condition_snapshot(after_view)

    before_atoms: Optional[int] = None
    if isinstance(before_view, dict):
        b_struct = before_view.get("structure") or {}
        before_atoms = int(b_struct.get("atom_count", len(before_view.get("atom_ids") or ())) or 0)
    after_atoms: Optional[int] = None
    after_name = ""
    if isinstance(after_view, dict):
        a_struct = after_view.get("structure") or {}
        after_atoms = int(a_struct.get("atom_count", len(after_view.get("atom_ids") or ())) or 0)
        after_name = str(after_view.get("name") or "")

    return _describe_edit_delta_from_snapshots(
        operation=operation,
        payload=payload,
        before_revision=before_rev,
        after_revision=after_rev,
        before_snapshot=before_snap,
        after_snapshot=after_snap,
        before_atom_count=before_atoms,
        after_atom_count=after_atoms,
        after_name=after_name,
    )


# ---------------------------------------------------------------------------
# 2. RevisionEntry & RevisionTimeline
# ---------------------------------------------------------------------------


def sanitize_lineage(raw: Any, extra_tokens: Iterable[str] = ()) -> dict[str, Any]:
    """Strictly sanitize lineage metadata, stripping secret keys and redacting tokens."""
    if not isinstance(raw, dict):
        return {}
    cleaned = _strip_secret_keys(raw, extra_tokens=extra_tokens)
    if not isinstance(cleaned, dict):
        return {}
    result: dict[str, Any] = {}
    rnd = _opt_int(cleaned.get("round"))
    if rnd is not None:
        result["round"] = rnd
    parent_job = cleaned.get("parent_job_id")
    if isinstance(parent_job, str) and parent_job.strip():
        result["parent_job_id"] = _redact_sensitive_text(parent_job.strip(), extra_tokens=extra_tokens)
    parent_idx = _opt_int(cleaned.get("parent_candidate_index"))
    if parent_idx is not None:
        result["parent_candidate_index"] = parent_idx
    input_sid = cleaned.get("input_session_id")
    if isinstance(input_sid, str) and input_sid.strip():
        result["input_session_id"] = _redact_sensitive_text(input_sid.strip(), extra_tokens=extra_tokens)
    return result


_sanitize_lineage = sanitize_lineage


def _sanitize_snapshot(raw: Any, extra_tokens: Iterable[str] = ()) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return _empty_snapshot()
    cleaned = _strip_secret_keys(raw, extra_tokens=extra_tokens)
    if not isinstance(cleaned, dict):
        return _empty_snapshot()

    annotations: dict[str, list[dict[str, Any]]] = {}
    raw_ann = cleaned.get("annotations")
    if isinstance(raw_ann, dict):
        for k, rows in raw_ann.items():
            if not isinstance(rows, list):
                continue
            parsed_rows: list[dict[str, Any]] = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                cnt = _opt_int(row.get("count"))
                aic = _opt_int(row.get("atom_indices_count"))
                item: dict[str, Any] = {
                    "value": _strip_secret_keys(row.get("value"), extra_tokens=extra_tokens),
                    "count": cnt if cnt is not None else 0,
                    "atom_indices_count": aic if aic is not None else 0,
                }
                dig = row.get("digest")
                if isinstance(dig, str):
                    item["digest"] = _redact_sensitive_text(dig, max_len=32, extra_tokens=extra_tokens)
                parsed_rows.append(item)
            annotations[_redact_sensitive_text(str(k), extra_tokens=extra_tokens)] = parsed_rows

    condition_counts: dict[str, int] = {}
    raw_counts = cleaned.get("condition_counts")
    if isinstance(raw_counts, dict):
        for k, v in raw_counts.items():
            iv = _opt_int(v)
            if iv is not None:
                condition_counts[_redact_sensitive_text(str(k), extra_tokens=extra_tokens)] = iv

    centroids: dict[str, dict[str, list[float]]] = {}
    raw_centroids = cleaned.get("centroids")
    if isinstance(raw_centroids, dict):
        for k, cmap in raw_centroids.items():
            if not isinstance(cmap, dict):
                continue
            parsed_c: dict[str, list[float]] = {}
            for ch, vec in cmap.items():
                valid = _valid_vec3(vec)
                if valid is not None:
                    parsed_c[_redact_sensitive_text(str(ch), extra_tokens=extra_tokens)] = valid
            if parsed_c:
                centroids[_redact_sensitive_text(str(k), extra_tokens=extra_tokens)] = parsed_c

    centroid_digests: dict[str, dict[str, str]] = {}
    raw_cd = cleaned.get("centroid_digests")
    if isinstance(raw_cd, dict):
        for k, cmap in raw_cd.items():
            if not isinstance(cmap, dict):
                continue
            parsed_cd: dict[str, str] = {}
            for ch, dig in cmap.items():
                if isinstance(dig, str) and dig:
                    parsed_cd[_redact_sensitive_text(str(ch), extra_tokens=extra_tokens)] = _redact_sensitive_text(
                        dig, max_len=32, extra_tokens=extra_tokens
                    )
            if parsed_cd:
                centroid_digests[_redact_sensitive_text(str(k), extra_tokens=extra_tokens)] = parsed_cd

    groups: dict[str, list[dict[str, Any]]] = {}
    raw_groups = cleaned.get("groups")
    if isinstance(raw_groups, dict):
        for k, rows in raw_groups.items():
            if not isinstance(rows, list):
                continue
            parsed_g: list[dict[str, Any]] = []
            for row in rows:
                if not isinstance(row, dict) or "id" not in row:
                    continue
                cnt = _opt_int(row.get("count"))
                gitem: dict[str, Any] = {
                    "id": _strip_secret_keys(row["id"], extra_tokens=extra_tokens),
                    "count": cnt if cnt is not None else 0,
                }
                dig = row.get("digest")
                if isinstance(dig, str):
                    gitem["digest"] = _redact_sensitive_text(dig, max_len=32, extra_tokens=extra_tokens)
                parsed_g.append(gitem)
            if parsed_g:
                groups[_redact_sensitive_text(str(k), extra_tokens=extra_tokens)] = parsed_g

    segments: list[dict[str, Any]] = []
    raw_segs = cleaned.get("segments")
    if isinstance(raw_segs, list):
        for seg in raw_segs:
            if not isinstance(seg, dict):
                continue
            mn = _opt_int(seg.get("minimum"))
            mx = _opt_int(seg.get("maximum"))
            rl = _opt_int(seg.get("realized_length"))
            segments.append({
                "chain_id": _redact_sensitive_text(str(seg.get("chain_id") or ""), extra_tokens=extra_tokens),
                "minimum": mn if mn is not None else 0,
                "maximum": mx if mx is not None else 0,
                "realized_length": rl,
            })

    rc = _opt_int(cleaned.get("restraints_count"))
    rd = cleaned.get("restraints_digest")
    return {
        "annotations": annotations,
        "condition_counts": condition_counts,
        "centroids": centroids,
        "centroid_digests": centroid_digests,
        "groups": groups,
        "segments": segments,
        "restraints_count": rc if rc is not None else 0,
        "restraints_digest": (
            _redact_sensitive_text(rd, max_len=32, extra_tokens=extra_tokens) if isinstance(rd, str) else ""
        ),
    }


@dataclass
class RevisionEntry:
    session_id: str
    revision: int
    timestamp: float
    operation: str
    summary: str
    delta_lines: list[str] = field(default_factory=list)
    atom_count: int = 0
    chain_ids: list[str] = field(default_factory=list)
    snapshot: dict[str, Any] = field(default_factory=_empty_snapshot)

    def to_dict(self, extra_tokens: Iterable[str] = ()) -> dict[str, Any]:
        ts = _opt_float(self.timestamp)
        return {
            "session_id": _redact_sensitive_text(str(self.session_id or ""), extra_tokens=extra_tokens),
            "revision": int(self.revision),
            "timestamp": ts if ts is not None else 0.0,
            "operation": _redact_sensitive_text(str(self.operation or "open"), extra_tokens=extra_tokens),
            "summary": _redact_sensitive_text(str(self.summary or ""), extra_tokens=extra_tokens),
            "delta_lines": [
                _redact_sensitive_text(str(line), extra_tokens=extra_tokens) for line in self.delta_lines
            ],
            "atom_count": int(self.atom_count),
            "chain_ids": [_redact_sensitive_text(str(c), extra_tokens=extra_tokens) for c in self.chain_ids],
            "snapshot": _sanitize_snapshot(self.snapshot, extra_tokens=extra_tokens),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], extra_tokens: Iterable[str] = ()) -> "RevisionEntry":
        if not isinstance(data, dict):
            raise ValueError("RevisionEntry data must be a dict")
        raw_delta = data.get("delta_lines")
        delta_lines = (
            [_redact_sensitive_text(str(line), extra_tokens=extra_tokens) for line in raw_delta]
            if isinstance(raw_delta, list)
            else []
        )
        raw_chains = data.get("chain_ids")
        chain_ids = (
            [_redact_sensitive_text(str(c), extra_tokens=extra_tokens) for c in raw_chains]
            if isinstance(raw_chains, list)
            else []
        )
        snapshot = _sanitize_snapshot(data.get("snapshot"), extra_tokens=extra_tokens)
        rev = _opt_int(data.get("revision"))
        ts = _opt_float(data.get("timestamp"))
        ac = _opt_int(data.get("atom_count"))
        return cls(
            session_id=_redact_sensitive_text(str(data.get("session_id", "")), extra_tokens=extra_tokens),
            revision=rev if rev is not None else 0,
            timestamp=ts if ts is not None else 0.0,
            operation=_redact_sensitive_text(str(data.get("operation", "open")), extra_tokens=extra_tokens),
            summary=_redact_sensitive_text(str(data.get("summary", "")), extra_tokens=extra_tokens),
            delta_lines=delta_lines,
            atom_count=ac if ac is not None else 0,
            chain_ids=chain_ids,
            snapshot=snapshot,
        )


class RevisionTimeline:
    """Per-session revision timeline with compact snapshots and display metadata."""

    DEFAULT_MAX_ENTRIES = 200

    def __init__(self, max_entries_per_session: int = DEFAULT_MAX_ENTRIES):
        self.max_entries_per_session = max(1, int(max_entries_per_session))
        self._entries: dict[str, list[RevisionEntry]] = {}
        self._sessions: dict[str, dict[str, Any]] = {}

    def _update_session_meta(
        self,
        session_id: str,
        label: Optional[str] = None,
        lineage: Optional[dict[str, Any]] = None,
        view_name: str = "",
    ) -> None:
        meta = self._sessions.setdefault(
            session_id,
            {
                "label": "",
                "lineage": {},
                "parent_job_id": None,
                "parent_candidate_index": None,
                "round_number": None,
            },
        )
        if label:
            meta["label"] = _redact_sensitive_text(str(label))
        elif not meta["label"] and view_name:
            meta["label"] = _redact_sensitive_text(str(view_name))
        if isinstance(lineage, dict):
            meta["lineage"] = _sanitize_lineage(lineage)
            parent_job = lineage.get("parent_job_id", lineage.get("job_id"))
            if parent_job is not None:
                meta["parent_job_id"] = _redact_sensitive_text(str(parent_job))
            parent_idx = _opt_int(lineage.get("parent_candidate_index", lineage.get("candidate_index")))
            if parent_idx is not None:
                meta["parent_candidate_index"] = parent_idx
            round_num = _opt_int(lineage.get("round_number", lineage.get("round")))
            if round_num is not None:
                meta["round_number"] = round_num

    def session_meta(self, session_id: str) -> dict[str, Any]:
        """Return display and lineage metadata stored for a session."""
        meta = self._sessions.get(str(session_id))
        if not isinstance(meta, dict):
            return {
                "label": "",
                "lineage": {},
                "parent_job_id": None,
                "parent_candidate_index": None,
                "round_number": None,
            }
        return dict(meta)

    def session_ids(self) -> list[str]:
        """Return all tracked session IDs."""
        return list(dict.fromkeys([*self._entries.keys(), *self._sessions.keys()]))

    def record(
        self,
        session_id: str,
        view: dict[str, Any],
        operation: str = "open",
        payload: Optional[dict[str, Any]] = None,
        label: Optional[str] = None,
        lineage: Optional[dict[str, Any]] = None,
    ) -> RevisionEntry:
        """Record a server view revision and compute its human-readable delta."""
        sid = str(session_id or (view.get("session_id") if isinstance(view, dict) else "") or "")
        structure = view.get("structure") if isinstance(view, dict) and isinstance(view.get("structure"), dict) else {}
        revision = int(view.get("revision", 0) or 0) if isinstance(view, dict) else 0
        atom_count = int(structure.get("atom_count", len((view or {}).get("atom_ids") or ())) or 0)
        chain_ids = [str(c) for c in (structure.get("chain_ids") or ())]
        view_name = str(view.get("name") or "") if isinstance(view, dict) else ""
        snapshot = extract_condition_snapshot(view)

        self._update_session_meta(sid, label=label, lineage=lineage, view_name=view_name)

        prev = self.latest(sid)
        if prev is not None and operation == "open" and prev.revision == revision and prev.snapshot == snapshot:
            return prev

        if prev is not None:
            delta_lines = diff_snapshots(prev.snapshot, snapshot)
            summary = _describe_edit_delta_from_snapshots(
                operation=operation,
                payload=payload,
                before_revision=prev.revision,
                after_revision=revision,
                before_snapshot=prev.snapshot,
                after_snapshot=snapshot,
                before_atom_count=prev.atom_count,
                after_atom_count=atom_count,
                after_name=label or view_name,
            )
        else:
            initial_diff = diff_snapshots(_empty_snapshot(), snapshot)
            delta_lines = ["初始状态"] if initial_diff == ["无条件变化"] and operation in ("open", "restore", "fork") else initial_diff
            summary = _describe_edit_delta_from_snapshots(
                operation=operation,
                payload=payload,
                before_revision=None,
                after_revision=revision,
                before_snapshot=None,
                after_snapshot=snapshot,
                before_atom_count=None,
                after_atom_count=atom_count,
                after_name=label or view_name,
            )

        entry = RevisionEntry(
            session_id=sid,
            revision=revision,
            timestamp=time.time(),
            operation=str(operation or "open"),
            summary=summary,
            delta_lines=delta_lines,
            atom_count=atom_count,
            chain_ids=chain_ids,
            snapshot=snapshot,
        )
        bucket = self._entries.setdefault(sid, [])
        bucket.append(entry)
        if len(bucket) > self.max_entries_per_session:
            self._entries[sid] = bucket[-self.max_entries_per_session:]
        return entry

    def history(self, session_id: str) -> list[RevisionEntry]:
        """Return ordered revision entries for a session."""
        return list(self._entries.get(str(session_id), ()))

    def latest(self, session_id: str) -> Optional[RevisionEntry]:
        """Return the most recent revision entry for a session, or None."""
        bucket = self._entries.get(str(session_id))
        return bucket[-1] if bucket else None

    def diff(self, session_id: str, rev_a: int, rev_b: int) -> list[str]:
        """Diff condition snapshots between two revision numbers in a session."""
        bucket = self._entries.get(str(session_id), ())
        entry_a = next((e for e in reversed(bucket) if e.revision == rev_a), None)
        entry_b = next((e for e in reversed(bucket) if e.revision == rev_b), None)
        if entry_a is None or entry_b is None:
            missing = [f"r{rev}" for rev, entry in ((rev_a, entry_a), (rev_b, entry_b)) if entry is None]
            return [f"未找到修订记录: {', '.join(missing)}"]
        return diff_snapshots(entry_a.snapshot, entry_b.snapshot)

    def to_dict(self, extra_tokens: Iterable[str] = ()) -> dict[str, Any]:
        sanitized_sessions: dict[str, dict[str, Any]] = {}
        for sid, meta in self._sessions.items():
            if not isinstance(meta, dict):
                continue
            parent_job = meta.get("parent_job_id")
            sanitized_sessions[_redact_sensitive_text(str(sid), extra_tokens=extra_tokens)] = {
                "label": _redact_sensitive_text(str(meta.get("label", "")), extra_tokens=extra_tokens),
                "lineage": _sanitize_lineage(meta.get("lineage"), extra_tokens=extra_tokens),
                "parent_job_id": (
                    _redact_sensitive_text(str(parent_job), extra_tokens=extra_tokens)
                    if isinstance(parent_job, str) and parent_job
                    else None
                ),
                "parent_candidate_index": _opt_int(meta.get("parent_candidate_index")),
                "round_number": _opt_int(meta.get("round_number")),
            }
        return {
            "max_entries_per_session": self.max_entries_per_session,
            "sessions": sanitized_sessions,
            "entries": {
                _redact_sensitive_text(str(sid), extra_tokens=extra_tokens): [
                    entry.to_dict(extra_tokens=extra_tokens) for entry in bucket
                ]
                for sid, bucket in self._entries.items()
            },
        }

    @classmethod
    def from_dict(
        cls,
        data: Optional[dict[str, Any]],
        extra_tokens: Iterable[str] = (),
    ) -> "RevisionTimeline":
        if not isinstance(data, dict):
            return cls()
        raw_cap = data.get("max_entries_per_session", cls.DEFAULT_MAX_ENTRIES)
        cap = int(raw_cap) if isinstance(raw_cap, int) and not isinstance(raw_cap, bool) and raw_cap > 0 else cls.DEFAULT_MAX_ENTRIES
        timeline = cls(max_entries_per_session=cap)

        raw_sessions = data.get("sessions")
        if isinstance(raw_sessions, dict):
            for sid, meta in raw_sessions.items():
                if not isinstance(meta, dict):
                    continue
                parent_job = meta.get("parent_job_id")
                timeline._sessions[_redact_sensitive_text(str(sid), extra_tokens=extra_tokens)] = {
                    "label": _redact_sensitive_text(str(meta.get("label", "")), extra_tokens=extra_tokens),
                    "lineage": _sanitize_lineage(meta.get("lineage"), extra_tokens=extra_tokens),
                    "parent_job_id": (
                        _redact_sensitive_text(str(parent_job), extra_tokens=extra_tokens)
                        if isinstance(parent_job, str) and parent_job
                        else None
                    ),
                    "parent_candidate_index": _opt_int(meta.get("parent_candidate_index")),
                    "round_number": _opt_int(meta.get("round_number")),
                }

        raw_entries = data.get("entries")
        if isinstance(raw_entries, dict):
            for sid, rows in raw_entries.items():
                if not isinstance(rows, list):
                    continue
                parsed: list[RevisionEntry] = []
                for row in rows:
                    try:
                        parsed.append(RevisionEntry.from_dict(row, extra_tokens=extra_tokens))
                    except (ValueError, TypeError):
                        continue
                if parsed:
                    timeline._entries[_redact_sensitive_text(str(sid), extra_tokens=extra_tokens)] = parsed[-cap:]
        return timeline


def _sanitize_revisions(raw: Any, extra_tokens: Iterable[str] = ()) -> dict[str, Any]:
    """Sanitize a RevisionTimeline or serialized revisions dict, stripping secrets and redacting tokens."""
    if isinstance(raw, RevisionTimeline):
        return raw.to_dict(extra_tokens=extra_tokens)
    return RevisionTimeline.from_dict(raw, extra_tokens=extra_tokens).to_dict(extra_tokens=extra_tokens)


# ---------------------------------------------------------------------------
# 3. ConditionPresetStore
# ---------------------------------------------------------------------------


def _sanitize_generation_options(
    options: Optional[dict[str, Any]],
    *,
    include_backend: bool = False,
    extra_tokens: Iterable[str] = (),
) -> dict[str, Any]:
    if not isinstance(options, dict):
        return {}
    cleaned = _strip_secret_keys(options, extra_tokens=extra_tokens)
    if not isinstance(cleaned, dict):
        return {}
    result: dict[str, Any] = {}
    allowed = BATCH_GENERATION_OPTION_KEYS if include_backend else GENERATION_OPTION_KEYS
    for key in allowed:
        if key not in cleaned:
            continue
        val = cleaned[key]
        if val is None:
            continue
        if key == "backend":
            if isinstance(val, str) and val.strip() and val.strip() != "default":
                result[key] = _redact_sensitive_text(val.strip(), extra_tokens=extra_tokens)
        elif key == "thinking":
            if isinstance(val, str) and val.strip():
                result[key] = _redact_sensitive_text(val.strip(), extra_tokens=extra_tokens)
        elif key in ("samples", "seed", "trajectory_stride"):
            iv = _opt_int(val)
            if iv is not None:
                result[key] = iv
        elif key in ("backbone_k", "latent_k", "partial_diffusion_percent"):
            fv = _opt_float(val)
            if fv is not None:
                result[key] = fv
        elif key == "partial_diffusion":
            bv = _opt_bool(val)
            if bv is not None:
                result[key] = bv
    return result


def _sanitize_rule_value(value: Any, extra_tokens: Iterable[str] = ()) -> Any:
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return _redact_sensitive_text(value, extra_tokens=extra_tokens)
    if isinstance(value, (list, tuple)):
        items: list[Any] = []
        for elem in value:
            sanitized_elem = _sanitize_rule_value(elem, extra_tokens=extra_tokens)
            if sanitized_elem is not None or elem is None:
                items.append(sanitized_elem)
        return items
    if isinstance(value, dict):
        return {
            _redact_sensitive_text(str(k), extra_tokens=extra_tokens): _sanitize_rule_value(
                v, extra_tokens=extra_tokens
            )
            for k, v in value.items()
            if not _is_secret_key(k)
        }
    return None


def _sanitize_condition_rules(rules: Any, extra_tokens: Iterable[str] = ()) -> list[dict[str, Any]]:
    if not isinstance(rules, list):
        return []
    sanitized: list[dict[str, Any]] = []
    for raw_rule in rules:
        if not isinstance(raw_rule, dict):
            continue
        cleaned = _strip_secret_keys(raw_rule, extra_tokens=extra_tokens)
        if not isinstance(cleaned, dict):
            continue
        row: dict[str, Any] = {}
        for field_name in CONDITION_RULE_KEYS:
            if field_name not in cleaned:
                continue
            val = cleaned[field_name]
            if field_name in ("condition", "key", "label", "chain", "scope"):
                if isinstance(val, str):
                    row[field_name] = _redact_sensitive_text(val, extra_tokens=extra_tokens)
            elif field_name == "count":
                iv = _opt_int(val)
                if iv is not None:
                    row[field_name] = iv
            elif field_name == "enabled":
                bv = _opt_bool(val)
                if bv is not None:
                    row[field_name] = bv
            elif field_name == "atom_indices":
                if isinstance(val, (list, tuple)):
                    indices = [_opt_int(x) for x in val]
                    row[field_name] = [x for x in indices if x is not None]
            elif field_name == "value":
                row[field_name] = _sanitize_rule_value(val, extra_tokens=extra_tokens)
        if row:
            sanitized.append(row)
    return sanitized


def extract_preset_from_view(view: dict[str, Any], generation_options: dict[str, Any]) -> dict[str, Any]:
    """Build portable generation options and condition rules from an active view."""
    snapshot = extract_condition_snapshot(view)
    rules: list[dict[str, Any]] = []

    for key, items in (snapshot.get("annotations") or {}).items():
        if not items:
            continue
        for item in items:
            rules.append({
                "condition": key,
                "key": key,
                "label": _condition_label(key),
                "value": item.get("value"),
                "count": int(item.get("count", 0) or 0),
                "enabled": True,
            })

    for key, chain_map in (snapshot.get("centroids") or {}).items():
        for chain, target in chain_map.items():
            rules.append({
                "condition": key,
                "key": key,
                "label": _condition_label(key),
                "chain": chain,
                "value": list(target),
                "enabled": True,
            })

    for key, group_rows in (snapshot.get("groups") or {}).items():
        for group in group_rows:
            rules.append({
                "condition": key,
                "key": key,
                "label": _condition_label(key),
                "value": group["id"],
                "count": int(group.get("count", 0) or 0),
                "enabled": True,
            })

    for seg in snapshot.get("segments") or ():
        rules.append({
            "condition": "segment",
            "key": "segment",
            "label": "可变片段",
            "chain": str(seg.get("chain_id", "")),
            "value": [int(seg.get("minimum", 0) or 0), int(seg.get("maximum", 0) or 0)],
            "count": int(seg.get("realized_length") or 0),
            "enabled": True,
        })

    restraints_count = int(snapshot.get("restraints_count", 0) or 0)
    if restraints_count:
        rules.append({
            "condition": "restraints",
            "key": "restraints",
            "label": "距离约束",
            "count": restraints_count,
            "enabled": True,
        })

    return {
        "generation_options": _sanitize_generation_options(generation_options, include_backend=False),
        "condition_rules": _sanitize_condition_rules(rules),
    }


class ConditionPresetStore:
    """Named reusable generation + condition preset store on disk."""

    def __init__(self, base_dir: Optional[Path] = None):
        self.base_dir = Path(base_dir) if base_dir is not None else DEFAULT_BASE_DIR
        self.presets_dir = self.base_dir / "presets"
        self._lock_path = self.presets_dir / ".presets.lock"

    def _preset_path(self, name: str) -> Path:
        cleaned = str(name or "").strip()
        if not cleaned:
            raise ValueError("预设名称不能为空。")
        digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:16]
        return self.presets_dir / f"preset_{digest}.json"

    def _normalize_preset(self, raw: Any) -> Optional[dict[str, Any]]:
        if not isinstance(raw, dict):
            return None
        name = str(raw.get("name") or "").strip()
        if not name:
            return None
        created = _opt_float(raw.get("created_at", 0.0))
        created_at = created if created is not None else 0.0
        return _strip_secret_keys({
            "name": name,
            "description": _redact_sensitive_text(str(raw.get("description") or "")),
            "created_at": created_at,
            "generation_options": _sanitize_generation_options(
                raw.get("generation_options"),
                include_backend=False,
            ),
            "condition_rules": _sanitize_condition_rules(raw.get("condition_rules")),
        })

    def list_presets(self) -> list[dict[str, Any]]:
        """List all valid saved presets sorted by creation time descending."""
        if not self.presets_dir.is_dir():
            return []
        by_name: dict[str, dict[str, Any]] = {}
        try:
            paths = sorted(self.presets_dir.glob("*.json"))
        except OSError:
            return []
        for path in paths:
            normalized = self._normalize_preset(_safe_read_json(path, None))
            if normalized is None:
                continue
            pname = normalized["name"]
            prev = by_name.get(pname)
            if prev is None or normalized["created_at"] >= prev["created_at"]:
                by_name[pname] = normalized
        presets = list(by_name.values())
        presets.sort(key=lambda item: (-item["created_at"], item["name"].casefold()))
        return presets

    def save_preset(
        self,
        name: str,
        generation_options: dict[str, Any],
        condition_rules: Optional[list[dict[str, Any]]] = None,
        description: str = "",
        extra_tokens: Iterable[str] = (),
    ) -> dict[str, Any]:
        """Atomically persist a named preset and return its stored representation."""
        cleaned_name = str(name or "").strip()
        if not cleaned_name:
            raise ValueError("预设名称不能为空。")
        preset = _strip_secret_keys(
            {
                "name": _redact_sensitive_text(cleaned_name, extra_tokens=extra_tokens),
                "description": _redact_sensitive_text(str(description or ""), extra_tokens=extra_tokens),
                "created_at": time.time(),
                "generation_options": _sanitize_generation_options(
                    generation_options,
                    include_backend=False,
                    extra_tokens=extra_tokens,
                ),
                "condition_rules": _sanitize_condition_rules(
                    list(condition_rules or []),
                    extra_tokens=extra_tokens,
                ),
            },
            extra_tokens=extra_tokens,
        )
        stored_name = str(preset.get("name") or cleaned_name)
        target_path = self._preset_path(stored_name)
        with _file_lock(self._lock_path):
            _atomic_write_json(target_path, preset, prefix=".preset-")
            # Remove any legacy filename copy with the same exact preset name
            for legacy_path in self._find_preset_files(stored_name):
                if legacy_path != target_path:
                    try:
                        legacy_path.unlink()
                    except OSError:
                        pass
        return preset

    def _find_preset_files(self, name: str) -> list[Path]:
        cleaned_name = str(name or "").strip()
        if not cleaned_name or not self.presets_dir.is_dir():
            return []
        matches: list[Path] = []
        seen: set[Path] = set()
        direct = self._preset_path(cleaned_name)
        direct_data = self._normalize_preset(_safe_read_json(direct, None))
        if direct_data is not None and direct_data["name"] == cleaned_name:
            matches.append(direct)
            seen.add(direct)
        try:
            paths = sorted(self.presets_dir.glob("*.json"))
        except OSError:
            return matches
        for path in paths:
            if path in seen:
                continue
            data = self._normalize_preset(_safe_read_json(path, None))
            if data is not None and data["name"] == cleaned_name:
                matches.append(path)
                seen.add(path)
        return matches

    def _find_preset_file(self, name: str) -> Optional[Path]:
        matches = self._find_preset_files(name)
        return matches[0] if matches else None

    def load_preset(self, name: str) -> Optional[dict[str, Any]]:
        """Load a named preset from disk, or return None if missing or corrupt."""
        path = self._find_preset_file(name)
        if path is None:
            return None
        return self._normalize_preset(_safe_read_json(path, None))

    def delete_preset(self, name: str) -> bool:
        """Delete a named preset from disk. Returns True if a preset was removed."""
        cleaned_name = str(name or "").strip()
        if not cleaned_name or not self.presets_dir.is_dir():
            return False
        removed = False
        with _file_lock(self._lock_path):
            for path in self._find_preset_files(cleaned_name):
                try:
                    path.unlink()
                    removed = True
                except OSError:
                    pass
        return removed


# ---------------------------------------------------------------------------
# 4. WorkspaceCacheStore & Endpoint Pool
# ---------------------------------------------------------------------------


def _sanitize_endpoint_pool(configs: Any, extra_tokens: Iterable[str] = ()) -> list[dict[str, Any]]:
    """Strip all secrets and keep only {url, label, enabled} for each unique endpoint."""
    if not isinstance(configs, list):
        return []
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in configs:
        if not isinstance(item, dict):
            continue
        url = _redact_sensitive_text(_normalize_url(item.get("url", "")), extra_tokens=extra_tokens)
        if not url or url in seen:
            continue
        seen.add(url)
        label = _redact_sensitive_text(str(item.get("label") or url).strip(), extra_tokens=extra_tokens)
        enabled = bool(item.get("enabled", True))
        result.append({"url": url, "label": label, "enabled": enabled})
    return result


def save_endpoint_pool(
    configs: list[dict[str, Any]],
    base_dir: Optional[Path] = None,
    extra_tokens: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Atomically persist multi-endpoint pool config without any tokens or secrets."""
    root = Path(base_dir) if base_dir is not None else DEFAULT_BASE_DIR
    sanitized = _sanitize_endpoint_pool(configs, extra_tokens=extra_tokens)
    with _file_lock(root / "endpoints_pool.lock"):
        _atomic_write_json(root / "endpoints_pool.json", sanitized, prefix=".endpoints-")
    return sanitized


def load_endpoint_pool(base_dir: Optional[Path] = None, extra_tokens: Iterable[str] = ()) -> list[dict[str, Any]]:
    """Load persisted multi-endpoint pool config, recovering gracefully if missing/corrupt."""
    root = Path(base_dir) if base_dir is not None else DEFAULT_BASE_DIR
    raw = _safe_read_json(root / "endpoints_pool.json", [])
    return _sanitize_endpoint_pool(raw, extra_tokens=extra_tokens)


def sanitize_progress(raw: Any, extra_tokens: Iterable[str] = ()) -> dict[str, Any]:
    """Strictly sanitize shard progress metadata, stripping secrets and redacting tokens."""
    if not isinstance(raw, dict):
        return {}
    cleaned = _strip_secret_keys(raw, extra_tokens=extra_tokens)
    if not isinstance(cleaned, dict):
        return {}
    result: dict[str, Any] = {}
    for key in ("step", "total_steps", "completed", "total", "completed_samples", "done"):
        iv = _opt_int(cleaned.get(key))
        if iv is not None:
            result[key] = iv
    pct = _opt_float(cleaned.get("percent"))
    if pct is not None:
        result["percent"] = pct
    for key in ("stage", "message"):
        val = cleaned.get(key)
        if isinstance(val, str):
            result[key] = _redact_sensitive_text(val, extra_tokens=extra_tokens)
    return result


_sanitize_progress = sanitize_progress


def _sanitize_shard(raw: Any, extra_tokens: Iterable[str] = ()) -> Optional[dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    cleaned_raw = _strip_secret_keys(raw, extra_tokens=extra_tokens)
    if not isinstance(cleaned_raw, dict):
        return None
    job_id = str(cleaned_raw.get("job_id") or "").strip()
    if not job_id:
        return None
    shard_index = _opt_int(cleaned_raw.get("shard_index"))
    sample_count = _opt_int(cleaned_raw.get("sample_count"))
    seed = _opt_int(cleaned_raw.get("seed"))
    created_at = _opt_float(cleaned_raw.get("created_at"))
    updated_at = _opt_float(cleaned_raw.get("updated_at"))
    completed_at = _opt_float(cleaned_raw.get("completed_at"))
    warnings = sanitize_warnings(raw.get("warnings"), extra_tokens=extra_tokens)
    error = sanitize_error_text(raw.get("error"), extra_tokens=extra_tokens)

    shard: dict[str, Any] = {
        "job_id": _redact_sensitive_text(job_id, extra_tokens=extra_tokens),
        "shard_index": shard_index if shard_index is not None else 0,
        "endpoint_url": _redact_sensitive_text(
            _normalize_url(str(cleaned_raw.get("endpoint_url") or "")),
            extra_tokens=extra_tokens,
        ),
        "backend_id": _redact_sensitive_text(str(cleaned_raw.get("backend_id") or ""), extra_tokens=extra_tokens),
        "sample_count": sample_count if sample_count is not None else 1,
        "seed": seed if seed is not None else 0,
        "status": _redact_sensitive_text(str(cleaned_raw.get("status") or "pending"), extra_tokens=extra_tokens),
        "created_at": created_at if created_at is not None else 0.0,
        "updated_at": updated_at if updated_at is not None else 0.0,
        "completed_at": completed_at,
        "warnings": warnings,
        "error": error,
        "progress": sanitize_progress(raw.get("progress"), extra_tokens=extra_tokens),
        "lineage": sanitize_lineage(raw.get("lineage"), extra_tokens=extra_tokens),
    }
    if "batch_id" in cleaned_raw and cleaned_raw["batch_id"] is not None:
        shard["batch_id"] = _redact_sensitive_text(str(cleaned_raw["batch_id"]), extra_tokens=extra_tokens)
    if "session_id" in cleaned_raw and cleaned_raw["session_id"] is not None:
        shard["session_id"] = _redact_sensitive_text(str(cleaned_raw["session_id"]), extra_tokens=extra_tokens)
    rev = _opt_int(cleaned_raw.get("revision"))
    if rev is not None:
        shard["revision"] = rev
    if "remote_session_id" in cleaned_raw and cleaned_raw["remote_session_id"] is not None:
        shard["remote_session_id"] = _redact_sensitive_text(
            str(cleaned_raw["remote_session_id"]),
            extra_tokens=extra_tokens,
        )
    exp_designs = _opt_int(cleaned_raw.get("expected_designs"))
    if exp_designs is not None:
        shard["expected_designs"] = exp_designs
    completed_designs = _opt_int(cleaned_raw.get("completed_designs"))
    if completed_designs is not None and completed_designs >= 0:
        shard["completed_designs"] = completed_designs
    submitted = _opt_bool(cleaned_raw.get("submitted_to_server"))
    if submitted is not None:
        shard["submitted_to_server"] = submitted
    cancel_req = _opt_bool(cleaned_raw.get("cancel_requested"))
    if cancel_req is not None:
        shard["cancel_requested"] = cancel_req
    cancel_conf = _opt_bool(cleaned_raw.get("cancel_confirmed"))
    if cancel_conf is not None:
        shard["cancel_confirmed"] = cancel_conf
    state_gen = _opt_int(cleaned_raw.get("state_gen"))
    shard["state_gen"] = state_gen if state_gen is not None and state_gen >= 0 else 0
    return shard


def sanitize_shard_for_export(
    shard_dict: Any,
    extra_tokens: Iterable[str] = (),
) -> Optional[dict[str, Any]]:
    """Shared type-constrained, secret-stripped serializer for a shard (manifest & provenance)."""
    return _sanitize_shard(shard_dict, extra_tokens=extra_tokens)


def _sanitize_batch(raw: Any, extra_tokens: Iterable[str] = ()) -> Optional[dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    cleaned_raw = _strip_secret_keys(raw, extra_tokens=extra_tokens)
    if not isinstance(cleaned_raw, dict):
        return None
    batch_id = str(cleaned_raw.get("batch_id") or "").strip()
    if not batch_id:
        return None
    batch_number = _opt_int(cleaned_raw.get("batch_number"))
    input_revision = _opt_int(cleaned_raw.get("input_revision"))
    round_number = _opt_int(cleaned_raw.get("round_number"))
    created_at = _opt_float(cleaned_raw.get("created_at"))
    updated_at = _opt_float(cleaned_raw.get("updated_at"))

    shards: list[dict[str, Any]] = []
    raw_shards = raw.get("shards")
    if isinstance(raw_shards, list):
        for s in raw_shards:
            cleaned_shard = sanitize_shard_for_export(s, extra_tokens=extra_tokens)
            if cleaned_shard is not None:
                shards.append(cleaned_shard)

    batch: dict[str, Any] = {
        "batch_id": _redact_sensitive_text(batch_id, extra_tokens=extra_tokens),
        "batch_number": batch_number if batch_number is not None else 0,
        "label": _redact_sensitive_text(str(cleaned_raw.get("label") or ""), extra_tokens=extra_tokens),
        "input_session_id": _redact_sensitive_text(
            str(cleaned_raw.get("input_session_id") or ""),
            extra_tokens=extra_tokens,
        ),
        "input_label": _redact_sensitive_text(str(cleaned_raw.get("input_label") or ""), extra_tokens=extra_tokens),
        "input_revision": input_revision if input_revision is not None else 0,
        "round_number": round_number if round_number is not None else 1,
        "fingerprint": _redact_sensitive_text(str(cleaned_raw.get("fingerprint") or ""), extra_tokens=extra_tokens),
        "created_at": created_at if created_at is not None else 0.0,
        "options": _sanitize_generation_options(
            raw.get("options"),
            include_backend=True,
            extra_tokens=extra_tokens,
        ),
        "shards": shards,
    }
    if updated_at is not None:
        batch["updated_at"] = updated_at
    if "input_endpoint_url" in cleaned_raw and cleaned_raw["input_endpoint_url"] is not None:
        batch["input_endpoint_url"] = _redact_sensitive_text(
            _normalize_url(str(cleaned_raw["input_endpoint_url"])),
            extra_tokens=extra_tokens,
        )
    if isinstance(cleaned_raw.get("notes"), str) and cleaned_raw["notes"]:
        batch["notes"] = _redact_sensitive_text(cleaned_raw["notes"], extra_tokens=extra_tokens)
    return batch


def sanitize_batch_for_export(
    batch_dict: Any,
    extra_tokens: Iterable[str] = (),
) -> Optional[dict[str, Any]]:
    """Shared type-constrained, secret-stripped serializer for a batch (manifest & provenance)."""
    return _sanitize_batch(batch_dict, extra_tokens=extra_tokens)


def _sanitize_batches(batches_meta: Any, extra_tokens: Iterable[str] = ()) -> list[dict[str, Any]]:
    """Strictly whitelist persisted batch and shard fields; never embed CIF designs."""
    if not isinstance(batches_meta, list):
        return []
    cleaned: list[dict[str, Any]] = []
    for batch in batches_meta:
        row = sanitize_batch_for_export(batch, extra_tokens=extra_tokens)
        if row is not None:
            cleaned.append(row)
    return cleaned


_SHARD_STATUS_RANK: dict[str, int] = {
    "pending": 0,
    "queued": 1,
    "running": 2,
    "stale": 3,
    "failed": 4,
    "cancelled": 5,
    "complete": 6,
}


def _shard_completed_designs(shard: dict[str, Any]) -> int:
    direct = _opt_int(shard.get("completed_designs"))
    if direct is not None and direct >= 0:
        return direct
    progress = shard.get("progress")
    if isinstance(progress, dict):
        for key in ("completed_samples", "completed", "done"):
            val = _opt_int(progress.get(key))
            if val is not None and val >= 0:
                return val
    return 0


def _should_replace_shard(
    existing_shard: dict[str, Any],
    incoming_shard: dict[str, Any],
) -> bool:
    """Return True iff ``incoming_shard`` is monotonically newer than ``existing_shard``."""
    ex_gen = max(0, _opt_int(existing_shard.get("state_gen")) or 0)
    in_gen = max(0, _opt_int(incoming_shard.get("state_gen")) or 0)
    ex_status = str(existing_shard.get("status") or "pending").strip().lower()
    in_status = str(incoming_shard.get("status") or "pending").strip().lower()
    ex_upd = _opt_float(existing_shard.get("updated_at")) or 0.0
    in_upd = _opt_float(incoming_shard.get("updated_at")) or 0.0

    if ex_gen > 0 and in_gen > 0:
        if in_gen > ex_gen:
            return True
        if in_gen < ex_gen:
            return False
    elif ex_gen > 0 and in_gen == 0:
        return False
    elif ex_gen == 0 and in_gen > 0:
        if ex_status == "stale" and in_status in ("queued", "running", "complete", "failed", "cancelled") and in_upd >= ex_upd:
            return True

    ex_rank = _SHARD_STATUS_RANK.get(ex_status, 0)
    in_rank = _SHARD_STATUS_RANK.get(in_status, 0)
    if in_rank > ex_rank:
        return True
    if in_rank < ex_rank:
        return False

    ex_sub = bool(existing_shard.get("submitted_to_server", False))
    in_sub = bool(incoming_shard.get("submitted_to_server", False))
    if in_sub != ex_sub:
        return in_sub

    ex_placeholder = str(existing_shard.get("job_id") or "").startswith("pending-")
    in_placeholder = str(incoming_shard.get("job_id") or "").startswith("pending-")
    if ex_placeholder != in_placeholder:
        return not in_placeholder

    ex_cc = bool(existing_shard.get("cancel_confirmed", False))
    in_cc = bool(incoming_shard.get("cancel_confirmed", False))
    if in_cc != ex_cc:
        return in_cc

    ex_cr = bool(existing_shard.get("cancel_requested", False))
    in_cr = bool(incoming_shard.get("cancel_requested", False))
    if in_cr != ex_cr:
        return in_cr

    ex_cd = _shard_completed_designs(existing_shard)
    in_cd = _shard_completed_designs(incoming_shard)
    if in_cd != ex_cd:
        return in_cd > ex_cd

    return in_upd >= ex_upd


def _batch_freshness(batch: dict[str, Any]) -> float:
    ts = _opt_float(batch.get("updated_at"))
    best = ts if ts is not None else (_opt_float(batch.get("created_at")) or 0.0)
    for shard in batch.get("shards") or ():
        if isinstance(shard, dict):
            s_upd = _opt_float(shard.get("updated_at")) or 0.0
            if s_upd > best:
                best = s_upd
    return best


def _has_unique_shard_indices(shards: list[dict[str, Any]]) -> bool:
    seen: set[int] = set()
    for shard in shards:
        idx = _opt_int(shard.get("shard_index"))
        if idx is None or idx in seen:
            return False
        seen.add(idx)
    return True


def _merge_batch_pair(
    existing_batch: dict[str, Any],
    incoming_batch: dict[str, Any],
) -> dict[str, Any]:
    ex_shards = [s for s in (existing_batch.get("shards") or ()) if isinstance(s, dict)]
    in_shards = [s for s in (incoming_batch.get("shards") or ()) if isinstance(s, dict)]

    use_index = _has_unique_shard_indices(ex_shards) and _has_unique_shard_indices(in_shards)

    def _shard_key(shard: dict[str, Any]) -> tuple[str, Any]:
        if use_index:
            return ("idx", int(shard.get("shard_index", 0) or 0))
        return ("job", str(shard.get("job_id") or ""))

    merged_shards_map: dict[tuple[str, Any], dict[str, Any]] = {}
    for shard in ex_shards:
        merged_shards_map[_shard_key(shard)] = dict(shard)
    for shard in in_shards:
        key = _shard_key(shard)
        prev = merged_shards_map.get(key)
        if prev is None or _should_replace_shard(prev, shard):
            merged_shards_map[key] = dict(shard)

    merged_shards = sorted(
        merged_shards_map.values(),
        key=lambda s: (int(s.get("shard_index", 0) or 0), str(s.get("job_id") or "")),
    )

    ex_fresh = _batch_freshness(existing_batch)
    in_fresh = _batch_freshness(incoming_batch)
    if in_fresh >= ex_fresh:
        primary, secondary = incoming_batch, existing_batch
    else:
        primary, secondary = existing_batch, incoming_batch

    merged = dict(secondary)
    for k, v in primary.items():
        if k == "shards":
            continue
        if v is not None and v != "" and v != {}:
            merged[k] = v
        elif k not in merged:
            merged[k] = v
    merged["shards"] = merged_shards
    ex_upd = _opt_float(existing_batch.get("updated_at"))
    in_upd = _opt_float(incoming_batch.get("updated_at"))
    if ex_upd is not None or in_upd is not None:
        merged["updated_at"] = max(ex_upd or 0.0, in_upd or 0.0)
    return merged


def _merge_batches(
    existing: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for row in existing:
        if not isinstance(row, dict):
            continue
        bid = str(row.get("batch_id") or "")
        if not bid:
            continue
        prev = by_id.get(bid)
        by_id[bid] = _merge_batch_pair(prev, row) if prev is not None else dict(row)
    for row in incoming:
        if not isinstance(row, dict):
            continue
        bid = str(row.get("batch_id") or "")
        if not bid:
            continue
        prev = by_id.get(bid)
        by_id[bid] = _merge_batch_pair(prev, row) if prev is not None else dict(row)
    return list(by_id.values())


def _merge_revisions(
    existing: dict[str, Any],
    incoming: dict[str, Any],
    extra_tokens: Iterable[str] = (),
) -> dict[str, Any]:
    clean_existing = _sanitize_revisions(existing, extra_tokens=extra_tokens)
    clean_incoming = _sanitize_revisions(incoming, extra_tokens=extra_tokens)

    cap = (
        _opt_int(clean_incoming.get("max_entries_per_session"))
        or _opt_int(clean_existing.get("max_entries_per_session"))
        or RevisionTimeline.DEFAULT_MAX_ENTRIES
    )
    cap = max(1, cap)

    sessions: dict[str, dict[str, Any]] = {}
    for src in (clean_existing.get("sessions"), clean_incoming.get("sessions")):
        if isinstance(src, dict):
            for sid, meta in src.items():
                if isinstance(meta, dict):
                    sessions[str(sid)] = dict(meta)

    entries: dict[str, list[dict[str, Any]]] = {}
    old_entries = clean_existing.get("entries") if isinstance(clean_existing.get("entries"), dict) else {}
    new_entries = clean_incoming.get("entries") if isinstance(clean_incoming.get("entries"), dict) else {}
    for sid in dict.fromkeys([*old_entries.keys(), *new_entries.keys()]):
        merged_map: dict[tuple[int, str, float], dict[str, Any]] = {}
        for bucket in (old_entries.get(sid), new_entries.get(sid)):
            if not isinstance(bucket, list):
                continue
            for item in bucket:
                if not isinstance(item, dict):
                    continue
                key = (
                    int(item.get("revision", 0) or 0),
                    str(item.get("operation", "")),
                    round(float(item.get("timestamp", 0.0) or 0.0), 4),
                )
                merged_map[key] = item
        ordered = sorted(
            merged_map.values(),
            key=lambda row: (float(row.get("timestamp", 0.0) or 0.0), int(row.get("revision", 0) or 0)),
        )
        if ordered:
            entries[str(sid)] = ordered[-cap:]

    return _sanitize_revisions(
        {
            "max_entries_per_session": cap,
            "sessions": sessions,
            "entries": entries,
        },
        extra_tokens=extra_tokens,
    )


class _DualBaseDirMethod:
    """Allow calling pool helpers on both WorkspaceCacheStore class and instances."""

    def __init__(self, func):
        self._func = func

    def __get__(self, instance, owner=None):
        if instance is None:
            return self._func

        def bound(*args, **kwargs):
            if len(args) < 2 and ("base_dir" not in kwargs or kwargs["base_dir"] is None):
                kwargs["base_dir"] = instance.base_dir
            if hasattr(instance, "_collect_tokens"):
                if self._func is save_endpoint_pool:
                    if len(args) >= 3:
                        args = (*args[:2], instance._collect_tokens(args[2]), *args[3:])
                    else:
                        kwargs["extra_tokens"] = instance._collect_tokens(kwargs.get("extra_tokens", ()))
                elif self._func is load_endpoint_pool:
                    if len(args) >= 2:
                        args = (*args[:1], instance._collect_tokens(args[1]), *args[2:])
                    else:
                        kwargs["extra_tokens"] = instance._collect_tokens(kwargs.get("extra_tokens", ()))
            return self._func(*args, **kwargs)

        return bound


class WorkspaceCacheStore:
    """Endpoint-scoped persistent cache for manifests, timelines, metadata, and CIFs."""

    MAX_RECENT_SESSIONS = 50

    def __init__(
        self,
        endpoint_url: str,
        base_dir: Optional[Path] = None,
        token_provider: Optional[Callable[[], Iterable[str]]] = None,
    ):
        self.endpoint_url = _normalize_url(endpoint_url)
        self.base_dir = Path(base_dir) if base_dir is not None else DEFAULT_BASE_DIR
        self.endpoint_key = _endpoint_key(self.endpoint_url)
        self.endpoint_dir = self.base_dir / "endpoints" / self.endpoint_key
        self.manifest_path = self.endpoint_dir / "manifest.json"
        self._manifest_lock_path = self.endpoint_dir / "manifest.lock"
        self.cifs_dir = self.endpoint_dir / "cifs"
        self.refs_dir = self.endpoint_dir / "refs"
        self._token_provider = token_provider

    def _collect_tokens(self, extra_tokens: Iterable[str] = ()) -> tuple[str, ...]:
        collected: list[str] = []
        if extra_tokens:
            if isinstance(extra_tokens, str):
                collected.append(extra_tokens)
            else:
                collected.extend(str(t) for t in extra_tokens if t is not None)
        provider = self._token_provider
        if callable(provider):
            try:
                provided = provider()
            except Exception:
                provided = ()
            if provided:
                if isinstance(provided, str):
                    collected.append(provided)
                else:
                    collected.extend(str(t) for t in provided if t is not None)
        deduped = {tok.strip() for tok in collected if tok and tok.strip()}
        return tuple(sorted(deduped, key=len, reverse=True))

    def _default_manifest(self, extra_tokens: Iterable[str] = ()) -> dict[str, Any]:
        tokens = self._collect_tokens(extra_tokens)
        return {
            "endpoint_url": _redact_sensitive_text(self.endpoint_url, extra_tokens=tokens),
            "updated_at": 0.0,
            "batches": [],
            "revisions": RevisionTimeline().to_dict(extra_tokens=tokens),
            "candidate_meta": {},
            "recent_sessions": [],
        }

    def _normalize_candidate_meta(
        self,
        raw: Any,
        extra_tokens: Iterable[str] = (),
    ) -> dict[str, dict[str, Any]]:
        if not isinstance(raw, dict):
            return {}
        tokens = self._collect_tokens(extra_tokens)
        normalized: dict[str, dict[str, Any]] = {}
        for key, entry in raw.items():
            if not isinstance(entry, dict):
                continue
            normalized[_redact_sensitive_text(str(key), extra_tokens=tokens)] = {
                "starred": bool(entry.get("starred", False)),
                "tag": _redact_sensitive_text(str(entry.get("tag") or ""), extra_tokens=tokens),
                "note": _redact_sensitive_text(str(entry.get("note") or ""), extra_tokens=tokens),
            }
        return normalized

    def _normalize_recent_sessions(
        self,
        raw: Any,
        extra_tokens: Iterable[str] = (),
    ) -> list[dict[str, Any]]:
        if not isinstance(raw, list):
            return []
        tokens = self._collect_tokens(extra_tokens)
        result: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in raw:
            if not isinstance(row, dict):
                continue
            sid = _redact_sensitive_text(str(row.get("session_id") or "").strip(), extra_tokens=tokens)
            if not sid or sid in seen:
                continue
            seen.add(sid)
            rev = _opt_int(row.get("revision"))
            ts = _opt_float(row.get("updated_at"))
            result.append({
                "session_id": sid,
                "label": _redact_sensitive_text(str(row.get("label") or sid), extra_tokens=tokens),
                "revision": rev if rev is not None else 0,
                "updated_at": ts if ts is not None else 0.0,
            })
        return result[: self.MAX_RECENT_SESSIONS]

    def _merge_recent_sessions(
        self,
        existing: list[dict[str, Any]],
        incoming: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        by_sid: dict[str, dict[str, Any]] = {}
        for row in existing:
            sid = row["session_id"]
            by_sid[sid] = row
        for row in incoming:
            sid = row["session_id"]
            prev = by_sid.get(sid)
            if prev is None or row["updated_at"] >= prev["updated_at"]:
                by_sid[sid] = row
        merged = sorted(by_sid.values(), key=lambda r: -float(r.get("updated_at", 0.0) or 0.0))
        return merged[: self.MAX_RECENT_SESSIONS]

    def load_manifest(self, extra_tokens: Iterable[str] = ()) -> dict[str, Any]:
        """Load the endpoint manifest, gracefully recovering if missing or corrupt."""
        tokens = self._collect_tokens(extra_tokens)
        raw = _safe_read_json(self.manifest_path, None)
        if not isinstance(raw, dict):
            return self._default_manifest(extra_tokens=tokens)
        updated_at = _opt_float(raw.get("updated_at", 0.0))
        revisions = _sanitize_revisions(raw.get("revisions"), extra_tokens=tokens)
        return {
            "endpoint_url": _redact_sensitive_text(
                str(raw.get("endpoint_url") or self.endpoint_url),
                extra_tokens=tokens,
            ),
            "updated_at": updated_at if updated_at is not None else 0.0,
            "batches": _sanitize_batches(raw.get("batches"), extra_tokens=tokens),
            "revisions": revisions,
            "candidate_meta": self._normalize_candidate_meta(raw.get("candidate_meta"), extra_tokens=tokens),
            "recent_sessions": self._normalize_recent_sessions(raw.get("recent_sessions"), extra_tokens=tokens),
        }

    def save_manifest(
        self,
        batches_meta: list[dict[str, Any]],
        timeline: RevisionTimeline,
        candidate_meta: Optional[dict[str, Any]] = None,
        recent_sessions: Optional[list[dict[str, Any]]] = None,
        extra_tokens: Iterable[str] = (),
    ) -> dict[str, Any]:
        """Atomically persist the strictly whitelisted endpoint manifest with cross-instance merging."""
        tokens = self._collect_tokens(extra_tokens)
        incoming_batches = _sanitize_batches(batches_meta, extra_tokens=tokens)
        incoming_revisions = _sanitize_revisions(timeline, extra_tokens=tokens)
        incoming_meta = (
            self._normalize_candidate_meta(candidate_meta, extra_tokens=tokens)
            if candidate_meta is not None
            else None
        )
        incoming_recent = (
            self._normalize_recent_sessions(recent_sessions, extra_tokens=tokens)
            if recent_sessions is not None
            else None
        )

        with _file_lock(self._manifest_lock_path):
            existing = self.load_manifest(extra_tokens=tokens)
            merged_batches = _sanitize_batches(
                _merge_batches(existing.get("batches", []), incoming_batches),
                extra_tokens=tokens,
            )
            merged_revisions = _merge_revisions(
                existing.get("revisions", {}),
                incoming_revisions,
                extra_tokens=tokens,
            )
            merged_meta_raw = dict(existing.get("candidate_meta", {}))
            if incoming_meta is not None:
                merged_meta_raw.update(incoming_meta)
            merged_meta = self._normalize_candidate_meta(merged_meta_raw, extra_tokens=tokens)
            merged_recent_raw = (
                self._merge_recent_sessions(existing.get("recent_sessions", []), incoming_recent)
                if incoming_recent is not None
                else list(existing.get("recent_sessions", []))
            )
            merged_recent = self._normalize_recent_sessions(merged_recent_raw, extra_tokens=tokens)
            manifest = {
                "endpoint_url": _redact_sensitive_text(self.endpoint_url, extra_tokens=tokens),
                "updated_at": time.time(),
                "batches": merged_batches,
                "revisions": merged_revisions,
                "candidate_meta": merged_meta,
                "recent_sessions": merged_recent,
            }
            _atomic_write_json(self.manifest_path, manifest, prefix=".manifest-")
        return manifest

    def _cif_path(self, job_id: str, candidate_index: int) -> Path:
        if isinstance(candidate_index, bool) or not isinstance(candidate_index, int) or candidate_index < 0:
            raise ValueError("candidate_index 必须是非负整数。")
        safe_job = _safe_file_token(job_id)
        return self.cifs_dir / f"{safe_job}_{candidate_index}.cif"

    def save_candidate_cif(self, job_id: str, candidate_index: int, cif_text: str) -> Path:
        """Atomically save a candidate CIF file on disk."""
        if not isinstance(cif_text, str):
            raise TypeError("cif_text 必须是字符串。")
        path = self._cif_path(job_id, candidate_index)
        return _atomic_write_text(path, cif_text, prefix=".cif-")

    def load_candidate_cif(self, job_id: str, candidate_index: int) -> Optional[str]:
        """Lazily load a cached candidate CIF file from disk, or return None."""
        try:
            path = self._cif_path(job_id, candidate_index)
            if not path.is_file():
                return None
            return path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError, ValueError):
            return None

    def _ref_cif_path(self, batch_id: str) -> Path:
        safe_id = _safe_file_token(batch_id)
        return self.refs_dir / f"{safe_id}.cif"

    def save_reference_cif(self, batch_id: str, cif_text: str) -> Path:
        """Atomically save a batch's input reference CIF snapshot under refs/<safe_id>.cif."""
        if not isinstance(cif_text, str):
            raise TypeError("cif_text 必须是字符串。")
        path = self._ref_cif_path(batch_id)
        return _atomic_write_text(path, cif_text, prefix=".ref-")

    def load_reference_cif(self, batch_id: str) -> Optional[str]:
        """Load a batch's cached input reference CIF snapshot from disk, or return None."""
        try:
            path = self._ref_cif_path(batch_id)
            if not path.is_file():
                return None
            return path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError, ValueError):
            return None

    def get_candidate_meta(self, job_id: str, candidate_index: int) -> dict[str, Any]:
        """Return persisted star/tag/note metadata for a candidate."""
        manifest = self.load_manifest()
        key = f"{job_id}:{int(candidate_index)}"
        entry = manifest["candidate_meta"].get(key)
        if not isinstance(entry, dict):
            return {"starred": False, "tag": "", "note": ""}
        return dict(entry)

    def set_candidate_meta(
        self,
        job_id: str,
        candidate_index: int,
        *,
        starred: Optional[bool] = None,
        tag: Optional[str] = None,
        note: Optional[str] = None,
        extra_tokens: Iterable[str] = (),
    ) -> dict[str, Any]:
        """Update and persist star/tag/note metadata for a candidate under advisory lock."""
        if isinstance(candidate_index, bool) or not isinstance(candidate_index, int) or candidate_index < 0:
            raise ValueError("candidate_index 必须是非负整数。")
        tokens = self._collect_tokens(extra_tokens)
        key = _redact_sensitive_text(f"{job_id}:{candidate_index}", extra_tokens=tokens)
        with _file_lock(self._manifest_lock_path):
            manifest = self.load_manifest(extra_tokens=tokens)
            current = dict(manifest["candidate_meta"].get(key, {"starred": False, "tag": "", "note": ""}))
            if starred is not None:
                current["starred"] = bool(starred)
            if tag is not None:
                current["tag"] = _redact_sensitive_text(str(tag), extra_tokens=tokens)
            if note is not None:
                current["note"] = _redact_sensitive_text(str(note), extra_tokens=tokens)
            manifest["candidate_meta"][key] = current
            manifest["updated_at"] = time.time()
            _atomic_write_json(self.manifest_path, manifest, prefix=".manifest-")
        return dict(current)

    def record_recent_session(
        self,
        session_id: str,
        label: str,
        revision: int,
        extra_tokens: Iterable[str] = (),
    ) -> list[dict[str, Any]]:
        """Insert or move a session to the front of recent_sessions and persist under advisory lock."""
        tokens = self._collect_tokens(extra_tokens)
        sid = _redact_sensitive_text(str(session_id or "").strip(), extra_tokens=tokens)
        if not sid:
            raise ValueError("session_id 不能为空。")
        rev = int(revision)
        clean_label = _redact_sensitive_text(str(label or sid), extra_tokens=tokens)
        with _file_lock(self._manifest_lock_path):
            manifest = self.load_manifest(extra_tokens=tokens)
            recent = [row for row in manifest["recent_sessions"] if row.get("session_id") != sid]
            recent.insert(
                0,
                {
                    "session_id": sid,
                    "label": clean_label,
                    "revision": rev,
                    "updated_at": time.time(),
                },
            )
            manifest["recent_sessions"] = self._normalize_recent_sessions(
                recent[: self.MAX_RECENT_SESSIONS],
                extra_tokens=tokens,
            )
            manifest["updated_at"] = time.time()
            _atomic_write_json(self.manifest_path, manifest, prefix=".manifest-")
            result = list(manifest["recent_sessions"])
        return result

    save_endpoint_pool = _DualBaseDirMethod(save_endpoint_pool)
    load_endpoint_pool = _DualBaseDirMethod(load_endpoint_pool)
