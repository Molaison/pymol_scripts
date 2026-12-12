"""All PyMOL calls live on the Qt thread. Display IDs are never row indices."""

from __future__ import annotations

import hashlib
import math
import os
import re
import struct
import tempfile
from typing import Any, Optional, Sequence
import uuid
import weakref

from pymol import cmd

from pymolplugins.core.pymol_display import display_updates


_EXT_RE = re.compile(r"\.(?:mmcif|cif|pdb)$", re.IGNORECASE)
_NON_ASCII_ALNUM_RE = re.compile(r"[^A-Za-z0-9]+")
_MAX_OBJECT_NAME = 36

# Curated readable comparison palette using PyMOL 0xRRGGBB color syntax.
_COMPARE_PALETTE = (
    "0x2e86ab",
    "0xe07a5f",
    "0x3d9970",
    "0x9b5de5",
    "0xf2a541",
    "0xd64550",
    "0x00a896",
    "0x5c6bc0",
)


def _sanitize_object_name(label: Optional[str], prefix: str = "rfd4") -> str:
    """Build a PyMOL-safe ASCII/alphanumeric/underscore object name (max 36 chars).

    Args:
        label: Optional human-readable label or filename.
        prefix: Namespace prefix for the generated object name.

    Returns:
        Sanitized PyMOL object name at most 36 characters long.
    """
    clean_prefix = _NON_ASCII_ALNUM_RE.sub("_", str(prefix or "")).strip("_")
    raw = _EXT_RE.sub("", str(label or "").strip())
    body = _NON_ASCII_ALNUM_RE.sub("_", raw).strip("_")

    if not body:
        body = uuid.uuid4().hex[:8]

    if clean_prefix:
        prefix_head = clean_prefix.lower() + "_"
        if body.lower().startswith(prefix_head):
            combined = body
        elif body.lower() == clean_prefix.lower():
            combined = f"{clean_prefix}_{uuid.uuid4().hex[:6]}"
        else:
            combined = f"{clean_prefix}_{body}"
    else:
        combined = body

    if len(combined) > _MAX_OBJECT_NAME:
        combined = combined[:_MAX_OBJECT_NAME].rstrip("_")

    if not combined:
        combined = f"rfd4_{uuid.uuid4().hex[:8]}"
    elif combined[0].isdigit():
        combined = ("r_" + combined)[:_MAX_OBJECT_NAME].rstrip("_")

    return combined


def _group_object(group_name: str, obj_name: str) -> None:
    """Place a PyMOL object into a named group when supported by ``cmd``.

    Args:
        group_name: Target PyMOL group name.
        obj_name: Existing PyMOL object name.
    """
    if not group_name or not obj_name:
        return
    group_fn = getattr(cmd, "group", None)
    if not callable(group_fn):
        return
    try:
        group_fn(group_name, obj_name, "add")
    except TypeError:
        try:
            group_fn(group_name, obj_name)
        except Exception:
            pass
    except Exception:
        pass


_GEOM_CATEGORIES = ("_atom_site.", "_struct_conn.", "_chem_comp_bond.")


def _cif_geometry_key(cif_text: str) -> str:
    """Compute a deterministic digest of geometry and bond-topology sections in a CIF.

    Hashes only ``_atom_site.*``, ``_struct_conn.*``, and ``_chem_comp_bond.*``
    headers and rows, ignoring non-geometry annotation loops (such as ``_rfd4_*``)
    so annotation-only CIF updates continue to hit the zero-rebuild fast path.
    """
    hasher = hashlib.sha256()
    matched_any = False
    in_multiline = False
    keep_multiline = False
    in_loop = False
    in_loop_headers = False
    keep_loop = False

    for raw_line in cif_text.splitlines():
        if in_multiline:
            if raw_line.startswith(";"):
                in_multiline = False
                if keep_multiline:
                    hasher.update(b";\n")
                keep_multiline = False
            elif keep_multiline:
                hasher.update(raw_line.encode("utf-8"))
                hasher.update(b"\n")
            continue

        if raw_line.startswith(";"):
            in_multiline = True
            keep_multiline = keep_loop
            if keep_multiline:
                hasher.update(raw_line.encode("utf-8"))
                hasher.update(b"\n")
            continue

        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        lower = stripped.lower()
        if lower == "loop_":
            in_loop = True
            in_loop_headers = True
            keep_loop = False
            continue

        if lower.startswith(("data_", "save_", "stop_", "global_")):
            in_loop = False
            in_loop_headers = False
            keep_loop = False
            continue

        if stripped.startswith("_"):
            if in_loop and in_loop_headers:
                if stripped.startswith(_GEOM_CATEGORIES):
                    if not keep_loop:
                        hasher.update(b"loop_\n")
                    keep_loop = True
                    matched_any = True
                    hasher.update(stripped.encode("utf-8"))
                    hasher.update(b"\n")
                elif keep_loop:
                    hasher.update(stripped.encode("utf-8"))
                    hasher.update(b"\n")
                continue

            in_loop = False
            in_loop_headers = False
            keep_loop = False
            if stripped.startswith(_GEOM_CATEGORIES):
                matched_any = True
                hasher.update(stripped.encode("utf-8"))
                hasher.update(b"\n")
                if len(stripped.split(None, 1)) == 1:
                    keep_loop = True
            continue

        if in_loop:
            in_loop_headers = False
            if keep_loop:
                matched_any = True
                hasher.update(stripped.encode("utf-8"))
                hasher.update(b"\n")
        elif keep_loop:
            matched_any = True
            hasher.update(stripped.encode("utf-8"))
            hasher.update(b"\n")
            keep_loop = False

    if not matched_any:
        return hashlib.sha256(cif_text.encode("utf-8")).hexdigest()
    return hasher.hexdigest()


def _geometry_key(atom_ids: Sequence[int], cif_text: str) -> tuple[tuple[int, ...], str]:
    """Compute a deterministic geometry/topology cache key for a server view."""
    return tuple(int(atom_id) for atom_id in atom_ids), _cif_geometry_key(cif_text)


def _vec_sub(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _vec_dot(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _vec_cross(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _vec_norm(a: tuple[float, float, float]) -> float:
    return math.sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2])


def _mat3_vec(
    m: tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]],
    v: tuple[float, float, float],
) -> tuple[float, float, float]:
    return (
        m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
        m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
        m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2],
    )


def _rodrigues_align(
    u: tuple[float, float, float],
    v: tuple[float, float, float],
) -> tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]:
    """Build an exact proper rotation matrix R in SO(3) (det(R) = +1) mapping unit u -> unit v."""
    c = _vec_dot(u, v)
    k = _vec_cross(u, v)
    s2 = k[0] * k[0] + k[1] * k[1] + k[2] * k[2]
    if s2 > 1e-24 and (1.0 + c) > 1e-12:
        # R = I + [k]_x + [k]_x^2 * (1 / (1 + c))
        kx, ky, kz = k
        f = 1.0 / (1.0 + c)
        return (
            (1.0 - (ky * ky + kz * kz) * f, -kz + kx * ky * f, ky + kx * kz * f),
            (kz + kx * ky * f, 1.0 - (kx * kx + kz * kz) * f, -kx + ky * kz * f),
            (-ky + kx * kz * f, kx + ky * kz * f, 1.0 - (kx * kx + ky * ky) * f),
        )
    if c >= 0.0:
        return ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    # Antiparallel (v = -u): 180-degree proper rotation around a unit axis w perpendicular to u.
    ax, ay, az = abs(u[0]), abs(u[1]), abs(u[2])
    if ax <= ay and ax <= az:
        ref = (1.0, 0.0, 0.0)
    elif ay <= az:
        ref = (0.0, 1.0, 0.0)
    else:
        ref = (0.0, 0.0, 1.0)
    w = _vec_cross(u, ref)
    wn = _vec_norm(w)
    wx, wy, wz = w[0] / wn, w[1] / wn, w[2] / wn
    return (
        (2.0 * wx * wx - 1.0, 2.0 * wx * wy, 2.0 * wx * wz),
        (2.0 * wy * wx, 2.0 * wy * wy - 1.0, 2.0 * wy * wz),
        (2.0 * wz * wx, 2.0 * wz * wy, 2.0 * wz * wz - 1.0),
    )


def _principal_axis_3d(
    points: Sequence[tuple[float, float, float]],
    init_axis: tuple[float, float, float],
) -> tuple[float, float, float]:
    """Refine the dominant unit axis of centered 3D points via power iteration on P^T P."""
    m00 = m01 = m02 = m11 = m12 = m22 = 0.0
    for x, y, z in points:
        m00 += x * x
        m01 += x * y
        m02 += x * z
        m11 += y * y
        m12 += y * z
        m22 += z * z
    u = init_axis
    for _ in range(4):
        nx = m00 * u[0] + m01 * u[1] + m02 * u[2]
        ny = m01 * u[0] + m11 * u[1] + m12 * u[2]
        nz = m02 * u[0] + m12 * u[1] + m22 * u[2]
        norm = _vec_norm((nx, ny, nz))
        if norm <= 1e-15:
            break
        u = (nx / norm, ny / norm, nz / norm)
    return u


def _is_proper_axis_rigid_match(
    P: Sequence[tuple[float, float, float]],
    Q: Sequence[tuple[float, float, float]],
    u: tuple[float, float, float],
    tol: float,
) -> bool:
    """Verify exact SO(3) rigid match for collinear or near-collinear centered point sets.

    Constructs explicit proper rotations R = R_twist(s*v) @ R_align(u -> s*v) in SO(3)
    for both s in {+1, -1} (with optimal in-plane twist angle around s*v for any
    non-zero perpendicular components) and checks exact 3D Euclidean residual
    ``max_i || R @ p_i - q_i ||_2 <= tol``.
    """
    wx = wy = wz = 0.0
    for p, q in zip(P, Q):
        t = _vec_dot(p, u)
        wx += t * q[0]
        wy += t * q[1]
        wz += t * q[2]
    wn = _vec_norm((wx, wy, wz))
    candidate_axes: list[tuple[float, float, float]] = []
    if wn > 1e-12:
        v_base = (wx / wn, wy / wn, wz / wn)
        candidate_axes.append(v_base)
        candidate_axes.append((-v_base[0], -v_base[1], -v_base[2]))
    else:
        q_i1 = max(range(len(Q)), key=lambda i: _vec_norm(Q[i]))
        q_max = _vec_norm(Q[q_i1])
        if q_max <= 1e-12:
            return max(_vec_norm(p) for p in P) <= tol
        v_base = (Q[q_i1][0] / q_max, Q[q_i1][1] / q_max, Q[q_i1][2] / q_max)
        candidate_axes.append(v_base)
        candidate_axes.append((-v_base[0], -v_base[1], -v_base[2]))

    for axis_v in candidate_axes:
        R0 = _rodrigues_align(u, axis_v)
        P_rot = [_mat3_vec(R0, p) for p in P]
        # Optimal in-plane twist angle around axis_v for any non-zero perpendicular components.
        a_sum = 0.0
        b_sum = 0.0
        p_par_list: list[tuple[float, float, float]] = []
        p_perp_list: list[tuple[float, float, float]] = []
        for p_rot, q in zip(P_rot, Q):
            p_proj = _vec_dot(p_rot, axis_v)
            p_par = (p_proj * axis_v[0], p_proj * axis_v[1], p_proj * axis_v[2])
            p_perp = (p_rot[0] - p_par[0], p_rot[1] - p_par[1], p_rot[2] - p_par[2])
            q_proj = _vec_dot(q, axis_v)
            q_perp = (
                q[0] - q_proj * axis_v[0],
                q[1] - q_proj * axis_v[1],
                q[2] - q_proj * axis_v[2],
            )
            p_par_list.append(p_par)
            p_perp_list.append(p_perp)
            a_sum += _vec_dot(p_perp, q_perp)
            b_sum += _vec_dot(_vec_cross(axis_v, p_perp), q_perp)

        ab_norm = math.hypot(a_sum, b_sum)
        if ab_norm > 1e-15:
            cos_t = a_sum / ab_norm
            sin_t = b_sum / ab_norm
        else:
            cos_t = 1.0
            sin_t = 0.0

        within_tol = True
        for p_par, p_perp, q in zip(p_par_list, p_perp_list, Q):
            cross_vp = _vec_cross(axis_v, p_perp)
            rx = p_par[0] + cos_t * p_perp[0] + sin_t * cross_vp[0]
            ry = p_par[1] + cos_t * p_perp[1] + sin_t * cross_vp[1]
            rz = p_par[2] + cos_t * p_perp[2] + sin_t * cross_vp[2]
            if _vec_norm((rx - q[0], ry - q[1], rz - q[2])) > tol:
                within_tol = False
                break
        if within_tol:
            return True
    return False


def _is_proper_rigid_match_fallback(
    ref_coords: Sequence[tuple[float, float, float]],
    cur_coords: Sequence[tuple[float, float, float]],
    tol: float,
) -> bool:
    """Pure-Python proper-rotation (det(R) = +1) rigid-body verification fallback."""
    n = len(ref_coords)
    if n != len(cur_coords):
        return False
    if n <= 1:
        return True
    if n == 2:
        d_ref = _vec_norm(_vec_sub(ref_coords[0], ref_coords[1]))
        d_cur = _vec_norm(_vec_sub(cur_coords[0], cur_coords[1]))
        return abs(d_ref - d_cur) <= tol
    inv_n = 1.0 / n
    px = sum(p[0] for p in ref_coords) * inv_n
    py = sum(p[1] for p in ref_coords) * inv_n
    pz = sum(p[2] for p in ref_coords) * inv_n
    qx = sum(q[0] for q in cur_coords) * inv_n
    qy = sum(q[1] for q in cur_coords) * inv_n
    qz = sum(q[2] for q in cur_coords) * inv_n

    P = [(p[0] - px, p[1] - py, p[2] - pz) for p in ref_coords]
    Q = [(q[0] - qx, q[1] - qy, q[2] - qz) for q in cur_coords]

    p_norms = [_vec_norm(v) for v in P]
    q_norms = [_vec_norm(v) for v in Q]
    i1 = max(range(n), key=lambda i: p_norms[i])
    max_p = p_norms[i1]
    if max_p <= 1e-8:
        return max(q_norms) <= tol
    if q_norms[i1] <= 1e-8 or abs(max_p - q_norms[i1]) > tol:
        return False

    e1 = (P[i1][0] / max_p, P[i1][1] / max_p, P[i1][2] / max_p)
    f1 = (Q[i1][0] / q_norms[i1], Q[i1][1] / q_norms[i1], Q[i1][2] / q_norms[i1])

    def _perp_vec(v: tuple[float, float, float], axis: tuple[float, float, float]) -> tuple[float, float, float]:
        proj = _vec_dot(v, axis)
        return (v[0] - proj * axis[0], v[1] - proj * axis[1], v[2] - proj * axis[2])

    p_perps = [_perp_vec(v, e1) for v in P]
    p_perp_norms = [_vec_norm(v) for v in p_perps]
    i2 = max(range(n), key=lambda i: p_perp_norms[i])
    if p_perp_norms[i2] <= 1e-4:
        # Collinear / near-collinear 1D molecule: verify exact SO(3) rotation + 3D Euclidean residual <= tol.
        u_ref = _principal_axis_3d(P, e1)
        return _is_proper_axis_rigid_match(P, Q, u_ref, tol)

    q_perp_i2 = _perp_vec(Q[i2], f1)
    q_perp_i2_norm = _vec_norm(q_perp_i2)
    if q_perp_i2_norm <= 1e-8 or abs(p_perp_norms[i2] - q_perp_i2_norm) > tol:
        return False

    e2 = (
        p_perps[i2][0] / p_perp_norms[i2],
        p_perps[i2][1] / p_perp_norms[i2],
        p_perps[i2][2] / p_perp_norms[i2],
    )
    e3 = _vec_cross(e1, e2)
    f2 = (
        q_perp_i2[0] / q_perp_i2_norm,
        q_perp_i2[1] / q_perp_i2_norm,
        q_perp_i2[2] / q_perp_i2_norm,
    )
    f3 = _vec_cross(f1, f2)

    for p, q in zip(P, Q):
        c1, c2, c3 = _vec_dot(p, e1), _vec_dot(p, e2), _vec_dot(p, e3)
        rx = c1 * f1[0] + c2 * f2[0] + c3 * f3[0]
        ry = c1 * f1[1] + c2 * f2[1] + c3 * f3[1]
        rz = c1 * f1[2] + c2 * f2[2] + c3 * f3[2]
        if _vec_norm((rx - q[0], ry - q[1], rz - q[2])) > tol:
            return False
    return True


def _is_proper_rigid_match(
    ref_coords: Sequence[tuple[float, float, float]],
    cur_coords: Sequence[tuple[float, float, float]],
    tol: float = 2e-3,
) -> bool:
    """Verify that ``cur_coords`` matches ``ref_coords`` under a proper rigid motion (det(R) = +1).

    Uses Kabsch SVD superposition when NumPy is available (with an exact pure-Python
    fallback otherwise), strictly rejecting mirror reflections and any local 1- or 2-atom
    deformations across 3D, planar, and collinear geometries.
    """
    n = len(ref_coords)
    if n != len(cur_coords):
        return False
    if n == 0:
        return True
    for p, q in zip(ref_coords, cur_coords):
        if not (
            math.isfinite(p[0]) and math.isfinite(p[1]) and math.isfinite(p[2])
            and math.isfinite(q[0]) and math.isfinite(q[1]) and math.isfinite(q[2])
        ):
            return False
    if n == 1:
        return True
    if n == 2:
        d_ref = _vec_norm(_vec_sub(ref_coords[0], ref_coords[1]))
        d_cur = _vec_norm(_vec_sub(cur_coords[0], cur_coords[1]))
        return abs(d_ref - d_cur) <= tol

    try:
        import numpy as np
    except Exception:
        return _is_proper_rigid_match_fallback(ref_coords, cur_coords, tol)

    P = np.asarray(ref_coords, dtype=np.float64)
    Q = np.asarray(cur_coords, dtype=np.float64)
    P = P - P.mean(axis=0)
    Q = Q - Q.mean(axis=0)

    p_norms = np.linalg.norm(P, axis=1)
    q_norms = np.linalg.norm(Q, axis=1)
    max_p = float(p_norms.max())
    max_q = float(q_norms.max())
    if max_p <= 1e-8:
        return max_q <= tol
    if max_q <= 1e-8:
        return False

    H = P.T @ Q
    U, S, Vt = np.linalg.svd(H)
    R = Vt.T @ U.T
    if float(np.linalg.det(R)) < 0.0:
        # Enforce strictly proper rotation det(R) = +1:
        # for genuinely 3D non-planar molecules (S[2] > 1e-4) this rejects mirror reflections;
        # for planar/collinear molecules flipping the nullspace singular vector yields a valid SO(3) rotation.
        Vt = Vt.copy()
        Vt[-1, :] *= -1.0
        R = Vt.T @ U.T

    residual = P @ R.T - Q
    max_err = float(np.linalg.norm(residual, axis=1).max())
    if max_err <= tol:
        return True

    if float(S[1]) <= 1e-4:
        # Collinear / near-collinear geometry: refine with exact SO(3) axis alignment + optimal
        # in-plane twist angle and verify exact 3D Euclidean residual <= tol.
        _, _, p_vt = np.linalg.svd(P, full_matrices=False)
        u_arr = p_vt[0]
        p_proj = P @ u_arr
        p_perp_max = float(np.linalg.norm(P - np.outer(p_proj, u_arr), axis=1).max())
        if p_perp_max <= 1e-4:
            u_ref = (float(u_arr[0]), float(u_arr[1]), float(u_arr[2]))
            P_list = [(float(row[0]), float(row[1]), float(row[2])) for row in P]
            Q_list = [(float(row[0]), float(row[1]), float(row[2])) for row in Q]
            return _is_proper_axis_rigid_match(P_list, Q_list, u_ref, tol)

    return False


def _setting_index_for_name(setting_name: str) -> Optional[int]:
    """Resolve PyMOL integer setting index for ``setting_name`` if available."""
    try:
        from pymol import setting as pymol_setting

        get_index = getattr(pymol_setting, "_get_index", None)
        if callable(get_index):
            idx = get_index(setting_name)
            if idx is not None:
                return int(idx)
        index_dict = getattr(pymol_setting, "index_dict", None) or {}
        if setting_name in index_dict:
            return int(index_dict[setting_name])
    except Exception:
        pass
    return None


def _detect_explicit_atom_float_setting(
    source: str,
    setting_name: str,
    selection: Optional[str] = None,
) -> dict[int, float]:
    """Detect atoms with an explicit atom-level float setting on ``source``.

    Temporarily probes ``setting_name`` at the object level on ``source`` so that
    atoms explicitly set to the same value as the object/global default are still
    reliably distinguished from inheriting atoms.

    Args:
        source: PyMOL object name.
        setting_name: Float setting name (e.g. ``"sphere_scale"`` or ``"stick_radius"``).
        selection: Optional PyMOL selection scope (defaults to ``f"model {source}"``).

    Returns:
        Mapping ``{atom_id: explicit_float_value}`` for explicit atoms only.
    """
    iterate_fn = getattr(cmd, "iterate", None)
    if not source or not callable(iterate_fn):
        return {}
    sel = selection or f"model {source}"
    val1: dict[int, float] = {}
    try:
        iterate_fn(
            sel,
            f"_v = s.{setting_name}; _out.__setitem__(int(ID), float(_v)) if _v is not None else None",
            space={"_out": val1},
        )
    except Exception:
        return {}
    if not val1:
        return {}

    had_obj_override = False
    old_obj_raw: Any = None
    sidx = _setting_index_for_name(setting_name)
    get_obj_settings = getattr(cmd, "get_object_settings", None)
    has_obj_api = False
    if callable(get_obj_settings) and sidx is not None:
        try:
            raw_settings = get_obj_settings(source) or ()
            has_obj_api = True
            for item in raw_settings:
                if isinstance(item, (list, tuple)) and len(item) >= 3 and int(item[0]) == sidx:
                    had_obj_override = True
                    old_obj_raw = item[2]
                    break
        except Exception:
            has_obj_api = False

    try:
        old_obj_val = float(cmd.get_setting_float(setting_name, source))
    except Exception:
        return {}

    if not has_obj_api:
        try:
            global_val = float(cmd.get_setting_float(setting_name))
            if abs(old_obj_val - global_val) > 1e-6:
                had_obj_override = True
                old_obj_raw = old_obj_val
        except Exception:
            pass

    probe_val = old_obj_val + 0.13579
    val2: dict[int, float] = {}
    try:
        cmd.set(setting_name, probe_val, source)
        iterate_fn(
            sel,
            f"_v = s.{setting_name}; _out.__setitem__(int(ID), float(_v)) if _v is not None else None",
            space={"_out": val2},
        )
    except Exception:
        return {aid: v for aid, v in val1.items() if abs(v - old_obj_val) > 1e-5}
    finally:
        try:
            if had_obj_override:
                cmd.set(setting_name, old_obj_raw if old_obj_raw is not None else old_obj_val, source)
            else:
                unset_fn = getattr(cmd, "unset", None)
                if callable(unset_fn):
                    unset_fn(setting_name, source)
                else:
                    cmd.set(setting_name, old_obj_val, source)
        except Exception:
            try:
                cmd.set(setting_name, old_obj_val, source)
            except Exception:
                pass

    return {
        aid: v1
        for aid, v1 in val1.items()
        if aid in val2 and abs(val2[aid] - v1) <= 1e-4
    }


def _restore_atom_setting_map(
    source: str,
    setting_name: str,
    values_by_id: dict[int, Any],
) -> None:
    """Restore explicit atom-level settings strictly on the specified atom IDs."""
    if not source or not values_by_id:
        return
    alter_fn = getattr(cmd, "alter", None)
    if not callable(alter_fn):
        return
    tmp_sel = "_rfd4_rst_" + uuid.uuid4().hex[:8]
    try:
        cmd.select_list(tmp_sel, source, sorted(values_by_id.keys()), mode="id", quiet=1)
        alter_fn(
            tmp_sel,
            f"s.{setting_name} = _vals[int(ID)]",
            space={"_vals": values_by_id},
        )
    except Exception:
        pass
    finally:
        try:
            cmd.delete(tmp_sel)
        except Exception:
            pass


def _empty_selection_info(summary: str = "未选择原子") -> dict[str, Any]:
    return {
        "atom_count": 0,
        "residue_count": 0,
        "chains": [],
        "indices": [],
        "residues": [],
        "summary": summary,
    }


class DisplayBridge:
    """Manage RFD4 PyMOL objects, zero-rebuild reloads, validation, and comparisons."""

    _group_object = staticmethod(_group_object)
    _is_proper_rigid_match = staticmethod(_is_proper_rigid_match)

    def __init__(self) -> None:
        self.objects: dict[str, str] = {}
        self.signatures: dict[str, Any] = {}
        self.topology_signatures: dict[str, Any] = {}
        self.ref_coords: dict[str, list[tuple[float, float, float]]] = {}
        self.placeholder_keys: dict[str, tuple[int, ...]] = {}
        self._placeholder_baselines: dict[str, dict[int, tuple[int, int, Optional[float]]]] = {}
        self._placeholder_ids_by_obj: dict[str, set[int]] = {}
        self._previews: list[Any] = []
        self.atom_maps: dict[str, dict[int, int]] = {}
        self.geometry_hashes: dict[str, Any] = {}
        self.local_objects: dict[str, str] = {}
        self.preview_object = None
        self.selection_name = "rfd4_selection_" + uuid.uuid4().hex[:8]

    def register_preview(self, preview: Any) -> None:
        """Register a ``ConditionPreview`` weakly so placeholder edits coordinate with active overlays."""
        if preview is None:
            return
        alive: list[Any] = []
        already = False
        for ref in self._previews:
            target = ref()
            if target is None:
                continue
            if target is preview:
                already = True
            alive.append(ref)
        if not already:
            try:
                alive.append(weakref.ref(preview))
            except TypeError:
                pass
        self._previews = alive

    def _live_previews(self) -> list[Any]:
        alive_refs: list[Any] = []
        targets: list[Any] = []
        for ref in self._previews:
            target = ref()
            if target is not None:
                alive_refs.append(ref)
                targets.append(target)
        self._previews = alive_refs
        return targets

    def placeholder_atom_ids(self, obj_or_sid: str) -> set[int]:
        """Return currently styled placeholder atom IDs for a managed object or session ID."""
        if not obj_or_sid:
            return set()
        if obj_or_sid in self._placeholder_ids_by_obj:
            return set(self._placeholder_ids_by_obj[obj_or_sid])
        mapped_obj = self.objects.get(obj_or_sid)
        if mapped_obj and mapped_obj in self._placeholder_ids_by_obj:
            return set(self._placeholder_ids_by_obj[mapped_obj])
        if obj_or_sid in self.placeholder_keys:
            return set(self.placeholder_keys[obj_or_sid])
        return set()

    def placeholder_baseline_for(self, obj: str) -> dict[int, tuple[int, int, Optional[float]]]:
        """Return a shallow copy of the true pre-placeholder baseline for atoms on ``obj``."""
        return dict(self._placeholder_baselines.get(obj, ()))

    def reapply_placeholders(
        self,
        obj: str,
        placeholder_ids: Optional[Sequence[int]] = None,
    ) -> None:
        """Re-apply visual placeholder styling without overwriting saved pre-placeholder baselines."""
        if not obj:
            return
        if placeholder_ids is None:
            ids = sorted(self._placeholder_ids_by_obj.get(obj, ()))
        else:
            ids = sorted({int(x) for x in placeholder_ids})
        if not ids:
            return
        try:
            if obj not in cmd.get_names("objects"):
                return
        except Exception:
            return
        tmp_sel = "_rfd4_ph_" + uuid.uuid4().hex[:8]
        try:
            cmd.select_list(tmp_sel, obj, ids, mode="id", quiet=1)
            cmd.show("spheres", tmp_sel)
            cmd.set("sphere_scale", 0.18, tmp_sel)
            cmd.color("gray70", tmp_sel)
        finally:
            try:
                cmd.delete(tmp_sel)
            except Exception:
                pass

    @staticmethod
    def _topology_from_model(model: Any) -> tuple[int, str, tuple[int, ...]]:
        atoms = model.atom
        atom_count = len(atoms)
        atom_ids = tuple(int(atom.id) for atom in atoms)
        hasher = hashlib.sha256()
        for atom in atoms:
            elem = str(getattr(atom, "symbol", None) or getattr(atom, "elem", None) or "").strip().upper()
            hasher.update(
                (
                    f"{int(atom.id)}\0{getattr(atom, 'name', '')}\0"
                    f"{getattr(atom, 'resn', '')}\0{getattr(atom, 'resi', '')}\0"
                    f"{getattr(atom, 'chain', '')}\0{elem}\n"
                ).encode("utf-8")
            )
        bonds: list[tuple[int, int, int]] = []
        for bond in getattr(model, "bond", ()) or ():
            indices = getattr(bond, "index", None)
            if not indices or len(indices) < 2:
                continue
            i0, i1 = int(indices[0]), int(indices[1])
            if 0 <= i0 < atom_count and 0 <= i1 < atom_count:
                a_id = atom_ids[i0]
                b_id = atom_ids[i1]
                order = int(getattr(bond, "order", 1))
                bonds.append((min(a_id, b_id), max(a_id, b_id), order))
        bonds.sort()
        hasher.update(f"\0BONDS:{len(bonds)}\n".encode("utf-8"))
        for a_id, b_id, order in bonds:
            hasher.update(f"{a_id}\0{b_id}\0{order}\n".encode("utf-8"))
        return atom_count, hasher.hexdigest(), atom_ids

    @staticmethod
    def _extract_coords(obj: str, model: Any, expected_count: int) -> list[tuple[float, float, float]]:
        get_coords = getattr(cmd, "get_coords", None)
        if callable(get_coords):
            coords = None
            try:
                coords = get_coords("model " + obj, 1)
            except TypeError:
                try:
                    coords = get_coords("model " + obj)
                except Exception:
                    coords = None
            except Exception:
                coords = None
            if coords is not None and len(coords) == expected_count:
                try:
                    return [(float(p[0]), float(p[1]), float(p[2])) for p in coords]
                except Exception:
                    pass
        if model is None:
            model = cmd.get_model("model " + obj, state=1)
        return [(float(atom.coord[0]), float(atom.coord[1]), float(atom.coord[2])) for atom in model.atom]

    @classmethod
    def _extract_ordered_coords(
        cls,
        obj: str,
        model: Any,
        expected_count: int,
    ) -> list[tuple[float, float, float]]:
        """Extract exact coordinates ordered deterministically by atom ID alongside topology."""
        if model is None:
            model = cmd.get_model("model " + obj, state=1)
        raw_coords = cls._extract_coords(obj, model, expected_count)
        atoms = model.atom
        n = len(raw_coords)
        if n <= 1 or len(atoms) != n:
            return raw_coords
        ids = [int(atom.id) for atom in atoms]
        if all(ids[i] <= ids[i + 1] for i in range(n - 1)):
            return raw_coords
        order = sorted(range(n), key=lambda i: (ids[i], i))
        return [raw_coords[i] for i in order]

    @staticmethod
    def _coords_hash(obj: str, model: Any, expected_count: int) -> str:
        coords_bytes: Optional[bytes] = None
        get_coords = getattr(cmd, "get_coords", None)
        if callable(get_coords):
            coords = None
            try:
                coords = get_coords("model " + obj, state=1)
            except TypeError:
                try:
                    coords = get_coords("model " + obj)
                except Exception:
                    coords = None
            except Exception:
                coords = None

            if coords is not None and len(coords) == expected_count:
                if hasattr(coords, "round") and hasattr(coords, "tobytes"):
                    try:
                        rounded = coords.round(3) + 0.0
                        coords_bytes = rounded.astype("<f8").tobytes()
                    except Exception:
                        coords_bytes = None
                else:
                    try:
                        buf = bytearray()
                        for point in coords:
                            buf.extend(
                                struct.pack(
                                    "<ddd",
                                    round(float(point[0]), 3) + 0.0,
                                    round(float(point[1]), 3) + 0.0,
                                    round(float(point[2]), 3) + 0.0,
                                )
                            )
                        coords_bytes = bytes(buf)
                    except Exception:
                        coords_bytes = None

        if coords_bytes is None:
            buf = bytearray()
            for atom in model.atom:
                x, y, z = atom.coord
                buf.extend(
                    struct.pack(
                        "<ddd",
                        round(float(x), 3) + 0.0,
                        round(float(y), 3) + 0.0,
                        round(float(z), 3) + 0.0,
                    )
                )
            coords_bytes = bytes(buf)

        return hashlib.sha256(coords_bytes).hexdigest()

    @staticmethod
    def topology_signature(obj: str) -> tuple[int, str, tuple[int, ...]]:
        """Compute a coordinate-independent topology signature for a PyMOL object.

        Args:
            obj: PyMOL object name.

        Returns:
            Deterministic comparable tuple ``(atom_count, topology_hash, atom_ids)``.
        """
        model = cmd.get_model("model " + obj, state=1)
        return DisplayBridge._topology_from_model(model)

    @staticmethod
    def signature(obj: str) -> tuple[int, str, str, tuple[int, ...]]:
        """Compute a fast deterministic signature covering topology and coordinates.

        Args:
            obj: PyMOL object name.

        Returns:
            Deterministic comparable tuple ``(atom_count, topo_hash, coords_hash, atom_ids)``.
        """
        model = cmd.get_model("model " + obj, state=1)
        atom_count, topo_hash, atom_ids = DisplayBridge._topology_from_model(model)
        coords_hash = DisplayBridge._coords_hash(obj, model, atom_count)
        return atom_count, topo_hash, coords_hash, atom_ids

    def _compute_signatures(
        self,
        obj: str,
        model: Any = None,
    ) -> tuple[tuple[int, str, tuple[int, ...]], tuple[int, str, str, tuple[int, ...]], list[tuple[float, float, float]]]:
        if model is None:
            model = cmd.get_model("model " + obj, state=1)
        atom_count, topo_hash, atom_ids = self._topology_from_model(model)
        coords_hash = self._coords_hash(obj, model, atom_count)
        ref_coords = self._extract_ordered_coords(obj, model, atom_count)
        topo_sig = (atom_count, topo_hash, atom_ids)
        full_sig = (atom_count, topo_hash, coords_hash, atom_ids)
        return topo_sig, full_sig, ref_coords

    def _commit_signatures(
        self,
        key: str,
        bundle: tuple[tuple[int, str, tuple[int, ...]], tuple[int, str, str, tuple[int, ...]], list[tuple[float, float, float]]],
    ) -> None:
        topo_sig, full_sig, ref_coords = bundle
        self.topology_signatures[key] = topo_sig
        self.signatures[key] = full_sig
        self.ref_coords[key] = ref_coords

    def _record_signatures(self, key: str, obj: str, model: Any = None) -> None:
        bundle = self._compute_signatures(obj, model=model)
        self._commit_signatures(key, bundle)

    def _style_placeholders(
        self,
        obj: str,
        placeholders: Sequence[int] = (),
        previous_placeholders: Sequence[int] = (),
    ) -> None:
        """Apply placeholder styling while recording/restoring exact per-atom baselines."""
        current_ids = sorted({int(x) for x in placeholders})
        current_set = set(current_ids)
        baselines = self._placeholder_baselines.setdefault(obj, {})
        prev_set = (
            {int(x) for x in previous_placeholders}
            | set(baselines.keys())
            | set(self._placeholder_ids_by_obj.get(obj, ()))
        )
        removed_ids = sorted(prev_set - current_set)

        if removed_ids:
            restore_map = {aid: baselines.pop(aid) for aid in removed_ids if aid in baselines}
            if restore_map:
                restore_ids = sorted(restore_map.keys())
                tmp_removed = "_rfd4_ph_" + uuid.uuid4().hex[:8]
                try:
                    cmd.select_list(tmp_removed, obj, restore_ids, mode="id", quiet=1)
                    unset_fn = getattr(cmd, "unset", None)
                    if callable(unset_fn):
                        try:
                            unset_fn("sphere_scale", tmp_removed)
                        except Exception:
                            pass
                    alter_fn = getattr(cmd, "alter", None)
                    if callable(alter_fn):
                        try:
                            alter_fn(
                                tmp_removed,
                                "color, reps = _base.get(int(ID), (color, reps, None))[:2]",
                                space={"_base": restore_map},
                            )
                        except Exception:
                            pass
                    explicit_scales = {
                        aid: entry[2] for aid, entry in restore_map.items() if entry[2] is not None
                    }
                    if explicit_scales:
                        _restore_atom_setting_map(obj, "sphere_scale", explicit_scales)
                    for refresh_name in ("recolor", "rebuild"):
                        fn = getattr(cmd, refresh_name, None)
                        if callable(fn):
                            try:
                                fn(tmp_removed if refresh_name == "recolor" else ("model " + obj))
                            except Exception:
                                pass
                finally:
                    try:
                        cmd.delete(tmp_removed)
                    except Exception:
                        pass

        newly_added_ids = [aid for aid in current_ids if aid not in baselines]
        if newly_added_ids:
            live_previews = self._live_previews()
            remaining_to_probe: list[int] = []
            for aid in newly_added_ids:
                from_preview = None
                for preview in live_previews:
                    getter = getattr(preview, "baseline_entry_for_atom", None)
                    if callable(getter):
                        entry = getter(obj, aid)
                        if entry is not None:
                            from_preview = entry
                            break
                if from_preview is not None:
                    baselines[aid] = from_preview
                else:
                    remaining_to_probe.append(aid)

            if remaining_to_probe:
                tmp_cap = "_rfd4_phcap_" + uuid.uuid4().hex[:8]
                try:
                    cmd.select_list(tmp_cap, obj, remaining_to_probe, mode="id", quiet=1)
                    iterate_fn = getattr(cmd, "iterate", None)
                    if callable(iterate_fn):
                        raw_state: dict[int, tuple[int, int]] = {}
                        try:
                            iterate_fn(
                                tmp_cap,
                                "_cap[int(ID)] = (int(color), int(reps))",
                                space={"_cap": raw_state},
                            )
                        except Exception:
                            pass
                        explicit_ss = _detect_explicit_atom_float_setting(
                            obj, "sphere_scale", selection=tmp_cap
                        )
                        for aid, (col, reps) in raw_state.items():
                            baselines[aid] = (col, reps, explicit_ss.get(aid))
                finally:
                    try:
                        cmd.delete(tmp_cap)
                    except Exception:
                        pass

        if current_ids:
            self._placeholder_ids_by_obj[obj] = set(current_ids)
            self.reapply_placeholders(obj, current_ids)
        else:
            self._placeholder_ids_by_obj.pop(obj, None)

        if not baselines:
            self._placeholder_baselines.pop(obj, None)

        for preview in self._live_previews():
            invalidate = getattr(preview, "invalidate_draw_cache", None)
            if callable(invalidate):
                try:
                    invalidate(obj)
                except Exception:
                    pass

    def _apply_default_style(self, obj: str, placeholders: Sequence[int] = ()) -> None:
        scope = "model " + obj
        cmd.hide("everything", scope)
        cmd.show("cartoon", scope)
        cmd.show("sticks", "(%s) and not polymer" % scope)
        cmd.color("cyan", "(%s) and elem C" % scope)
        if placeholders:
            self._style_placeholders(obj, placeholders)

    def load(
        self,
        view: dict[str, Any],
        label: Optional[str] = None,
        force_reload: bool = False,
        group: Optional[str] = None,
    ) -> str:
        """Load or fast-reuse a server structure view in PyMOL.

        Args:
            view: Server view payload containing ``session_id``, ``atom_ids``, and ``cif``.
            label: Optional semantic label used to build a readable PyMOL object name.
            force_reload: When True, bypasses the zero-rebuild fast path and reloads from CIF.
            group: Optional PyMOL group name to add the object into.

        Returns:
            PyMOL object name bound to ``view["session_id"]``.
        """
        sid = view["session_id"]
        atom_ids = view["atom_ids"]
        if len(set(atom_ids)) != len(atom_ids):
            raise ValueError("服务返回重复原子 ID，无法安全映射选择。")

        geometry_key = _geometry_key(atom_ids, view["cif"])
        atom_ids_tuple = geometry_key[0]
        placeholder_key = tuple(sorted(int(x) for x in view.get("placeholder_ids", ())))
        previous = self.objects.get(sid)
        existing_objects = set(cmd.get_names("objects"))

        # Zero-rebuild fast path: geometry/topology unchanged AND live PyMOL object still verified.
        if (
            not force_reload
            and previous is not None
            and previous in existing_objects
            and self.geometry_hashes.get(sid) == geometry_key
            and sid in self.topology_signatures
            and sid in self.ref_coords
        ):
            live_valid = False
            try:
                self.assert_current(sid, allow_rigid_move=True)
                current_ids = self.topology_signatures[sid][2]
                live_valid = current_ids == atom_ids_tuple or (
                    len(current_ids) == len(atom_ids_tuple) and set(current_ids) == set(atom_ids_tuple)
                )
            except ValueError:
                live_valid = False

            if live_valid:
                self.atom_maps[sid] = {value: i for i, value in enumerate(atom_ids_tuple)}
                prev_placeholders = self.placeholder_keys.get(sid, ())
                if prev_placeholders != placeholder_key:
                    with display_updates(cmd):
                        self._style_placeholders(
                            previous, placeholder_key, previous_placeholders=prev_placeholders
                        )
                    self.placeholder_keys[sid] = placeholder_key
                self.local_objects.pop(sid, None)
                if group:
                    _group_object(group, previous)
                return previous

        fresh = previous is None
        # A fresh native identity avoids stale same-name selection entries in
        # PyMOL 3.1 after repeated object replacement.
        base_name = _sanitize_object_name(label or view.get("name"), prefix="rfd4")
        obj = cmd.get_unused_name(base_name)
        if previous is not None and obj == previous:
            obj = cmd.get_unused_name(f"{base_name}_{uuid.uuid4().hex[:4]}")
        stage = cmd.get_unused_name("_rfd4_stage_" + uuid.uuid4().hex[:8])
        descriptor, path = tempfile.mkstemp(suffix=".cif", prefix="rfd4-view-")
        camera = cmd.get_view()
        sig_bundle = None
        committed = False
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                output.write(view["cif"])
            with display_updates(cmd):
                cmd.load(path, stage, state=1, format="cif", quiet=1, zoom=0)
                try:
                    os.unlink(path)
                except OSError:
                    pass
                staged_model = cmd.get_model("model " + stage, state=1)
                actual = [int(atom.id) for atom in staged_model.atom]
                if len(actual) != len(atom_ids_tuple) or set(actual) != set(atom_ids_tuple):
                    raise ValueError("PyMOL 显示原子与服务端映射不一致，已保留原输入。")
                sig_bundle = self._compute_signatures(stage, staged_model)
                self._apply_default_style(stage, placeholder_key)
                # All validation, signatures, and styling succeeded on staging object: atomic swap.
                cmd.set_name(stage, obj)
                # Commit metadata immediately once target object is live so post-commit cleanup
                # errors can never leave mappings stale or orphaned.
                committed = True
                if stage in self._placeholder_baselines:
                    self._placeholder_baselines[obj] = self._placeholder_baselines.pop(stage)
                if stage in self._placeholder_ids_by_obj:
                    self._placeholder_ids_by_obj[obj] = self._placeholder_ids_by_obj.pop(stage)
                self.objects[sid] = obj
                self.local_objects.pop(sid, None)
                self.atom_maps[sid] = {value: i for i, value in enumerate(atom_ids_tuple)}
                self.geometry_hashes[sid] = geometry_key
                self.placeholder_keys[sid] = placeholder_key
                self._commit_signatures(sid, sig_bundle)
                if previous is not None and previous != obj:
                    self._placeholder_baselines.pop(previous, None)
                    self._placeholder_ids_by_obj.pop(previous, None)
                    try:
                        if previous in cmd.get_names("objects"):
                            cmd.delete(previous)
                    except Exception:
                        pass
                if group:
                    _group_object(group, obj)
                try:
                    if fresh:
                        cmd.zoom("model " + obj, animate=0)
                    else:
                        cmd.set_view(camera)
                except Exception:
                    pass
        except Exception:
            if not committed:
                self._placeholder_baselines.pop(stage, None)
                self._placeholder_ids_by_obj.pop(stage, None)
                try:
                    if stage in cmd.get_names("objects"):
                        cmd.delete(stage)
                except Exception:
                    pass
                raise
        finally:
            try:
                if os.path.exists(path):
                    os.unlink(path)
            except OSError:
                pass

        return obj

    def load_local_cif(
        self,
        key: str,
        cif_text: str,
        label: Optional[str] = None,
        group: str = "rfd4_results",
    ) -> str:
        """Load a CIF string directly into PyMOL without a backend session round-trip.

        Args:
            key: Stable local key identifying the structure (e.g. candidate key).
            cif_text: Raw CIF/mmCIF content.
            label: Optional semantic label for readable PyMOL object naming.
            group: PyMOL group name for organizing previewed structures.

        Returns:
            PyMOL object name for the loaded local CIF.
        """
        local_geo_key = ("local", _cif_geometry_key(cif_text))
        previous = self.objects.get(key)
        existing_objects = set(cmd.get_names("objects"))

        if (
            previous is not None
            and previous in existing_objects
            and self.geometry_hashes.get(key) == local_geo_key
            and key in self.topology_signatures
            and key in self.ref_coords
        ):
            live_valid = False
            try:
                self.assert_current(key, allow_rigid_move=False)
                live_valid = True
            except ValueError:
                live_valid = False

            if live_valid:
                cmd.enable(previous)
                if group:
                    _group_object(group, previous)
                return previous

        fresh = previous is None
        base_name = _sanitize_object_name(label or key, prefix="rfd4")
        obj = cmd.get_unused_name(base_name)
        if previous is not None and obj == previous:
            obj = cmd.get_unused_name(f"{base_name}_{uuid.uuid4().hex[:4]}")
        stage = cmd.get_unused_name("_rfd4_stage_" + uuid.uuid4().hex[:8])
        descriptor, path = tempfile.mkstemp(suffix=".cif", prefix="rfd4-local-")
        camera = None if fresh else cmd.get_view()
        sig_bundle = None
        committed = False
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                output.write(cif_text)
            with display_updates(cmd):
                cmd.load(path, stage, state=1, format="cif", quiet=1, zoom=0)
                try:
                    os.unlink(path)
                except OSError:
                    pass
                staged_model = cmd.get_model("model " + stage, state=1)
                if not staged_model.atom:
                    raise ValueError("CIF 内容不包含有效原子，已保留原有显示对象。")
                sig_bundle = self._compute_signatures(stage, staged_model)
                self._apply_default_style(stage)
                # All validation, signatures, and styling succeeded on staging object: atomic swap.
                cmd.set_name(stage, obj)
                committed = True
                if stage in self._placeholder_baselines:
                    self._placeholder_baselines[obj] = self._placeholder_baselines.pop(stage)
                if stage in self._placeholder_ids_by_obj:
                    self._placeholder_ids_by_obj[obj] = self._placeholder_ids_by_obj.pop(stage)
                self.objects[key] = obj
                self.local_objects[key] = obj
                self.geometry_hashes[key] = local_geo_key
                self._commit_signatures(key, sig_bundle)
                if previous is not None and previous != obj:
                    self._placeholder_baselines.pop(previous, None)
                    self._placeholder_ids_by_obj.pop(previous, None)
                    try:
                        if previous in cmd.get_names("objects"):
                            cmd.delete(previous)
                    except Exception:
                        pass
                if group:
                    _group_object(group, obj)
                try:
                    if fresh:
                        cmd.zoom("model " + obj, animate=0)
                    elif camera is not None:
                        cmd.set_view(camera)
                except Exception:
                    pass
        except Exception:
            if not committed:
                self._placeholder_baselines.pop(stage, None)
                self._placeholder_ids_by_obj.pop(stage, None)
                try:
                    if stage in cmd.get_names("objects"):
                        cmd.delete(stage)
                except Exception:
                    pass
                raise
        finally:
            try:
                if os.path.exists(path):
                    os.unlink(path)
            except OSError:
                pass

        return obj

    def is_local_only(self, key: str) -> bool:
        """Return True if ``key`` is currently backed only by a local CIF preview."""
        return key in self.local_objects

    def drop_object(self, key: str) -> None:
        """Safely delete a managed PyMOL object and clear its bridge state.

        Args:
            key: Session ID or local preview key to remove.
        """
        obj = self.objects.pop(key, None)
        self.local_objects.pop(key, None)
        self.signatures.pop(key, None)
        self.topology_signatures.pop(key, None)
        self.ref_coords.pop(key, None)
        self.placeholder_keys.pop(key, None)
        if obj:
            self._placeholder_baselines.pop(obj, None)
            self._placeholder_ids_by_obj.pop(obj, None)
        self.atom_maps.pop(key, None)
        self.geometry_hashes.pop(key, None)
        if self.preview_object and self.preview_object[0] == key:
            self.preview_object = None
        if obj and obj in cmd.get_names("objects"):
            cmd.delete(obj)

    def cleanup_all(self) -> None:
        """Delete all PyMOL objects and selection managed by this bridge and clear all state."""
        try:
            existing_objects = set(cmd.get_names("objects"))
        except Exception:
            existing_objects = set()
        try:
            existing_all = set(cmd.get_names("all"))
        except Exception:
            existing_all = existing_objects

        objs_to_delete = list(dict.fromkeys(self.objects.values()))
        if self.preview_object and len(self.preview_object) >= 2 and self.preview_object[1]:
            if self.preview_object[1] not in objs_to_delete:
                objs_to_delete.append(self.preview_object[1])

        with display_updates(cmd):
            for obj in objs_to_delete:
                if obj and obj in existing_objects:
                    try:
                        cmd.delete(obj)
                    except Exception:
                        pass
            if self.selection_name and self.selection_name in existing_all:
                try:
                    cmd.delete(self.selection_name)
                except Exception:
                    pass

        self.objects.clear()
        self.local_objects.clear()
        self.signatures.clear()
        self.topology_signatures.clear()
        self.ref_coords.clear()
        self.placeholder_keys.clear()
        self._placeholder_baselines.clear()
        self._placeholder_ids_by_obj.clear()
        self.atom_maps.clear()
        self.geometry_hashes.clear()
        self.preview_object = None

    def assert_current(self, sid: str, allow_rigid_move: bool = False) -> str:
        """Verify that a managed PyMOL object still exists and matches expected state.

        Args:
            sid: Session ID or local object key.
            allow_rigid_move: When True, verifies bond-inclusive topology and exact
                proper-rotation (det(R) = +1) rigid-body geometry so rotations/translations/
                ``align`` are allowed while local coordinate edits, reflections, or bond
                changes are rejected.

        Returns:
            The validated PyMOL object name.
        """
        obj = self.objects.get(sid)
        if not obj or obj not in cmd.get_names("objects"):
            raise ValueError("当前 PyMOL 对象已删除，请重新打开输入。")

        model = cmd.get_model("model " + obj, state=1)
        current_topo = self._topology_from_model(model)
        expected_topo = self.topology_signatures.get(sid)
        if expected_topo is not None and current_topo != expected_topo:
            raise ValueError(
                "PyMOL 中的原子或键拓扑已改变。请恢复服务端显示，或将该对象"
                "作为新输入导入后重新设置条件。"
            )

        if allow_rigid_move:
            expected_coords = self.ref_coords.get(sid)
            if expected_coords is not None:
                cur_coords = self._extract_ordered_coords(obj, model, current_topo[0])
                if not _is_proper_rigid_match(expected_coords, cur_coords, tol=2e-3):
                    raise ValueError(
                        "当前对象几何结构已在 PyMOL 中被局部修改，请重新导入或从服务端重载。"
                    )
                return obj
            # Fallback if only full signature was populated externally.
            if expected_topo is None:
                coords_hash = self._coords_hash(obj, model, current_topo[0])
                current_sig = (current_topo[0], current_topo[1], coords_hash, current_topo[2])
                if current_sig != self.signatures.get(sid):
                    raise ValueError("PyMOL 中的原子、键或坐标已改变。请恢复服务端显示。")
            return obj

        coords_hash = self._coords_hash(obj, model, current_topo[0])
        current_sig = (current_topo[0], current_topo[1], coords_hash, current_topo[2])
        if current_sig != self.signatures.get(sid):
            if expected_topo is not None and current_topo == expected_topo:
                raise ValueError(
                    "PyMOL 中的结构坐标已移动或改变（原子拓扑未变）。请恢复服务端显示，"
                    "或允许刚体移动后继续；不能把显示坐标改动当作已同步的注释输入。"
                )
            raise ValueError(
                "PyMOL 中的原子、键或坐标已改变。请恢复服务端显示，或将该对象"
                "作为新输入导入后重新设置条件；不能把显示改动当作已同步的注释输入。"
            )
        return obj

    def _scoped_selection_query(
        self,
        sid: str,
        obj: str,
        expression: str,
        scope: str = "residue",
    ) -> str:
        visible = self.preview_object[1] if self.preview_object and self.preview_object[0] == sid else obj
        obj_scope = f"%{obj}" if visible == obj else f"(%{obj} or %{visible})"
        base = f"({expression or 'none'}) and {obj_scope}"
        if scope == "residue":
            return f"(byres ({base})) and {obj_scope}"
        if scope == "chain":
            return f"(bychain ({base})) and {obj_scope}"
        return base

    def selected_indices(
        self,
        sid: str,
        selection: str,
        allow_rigid_move: bool = False,
    ) -> list[int]:
        """Resolve a PyMOL selection expression to sorted 0-based server atom indices.

        Args:
            sid: Session ID.
            selection: PyMOL selection expression.
            allow_rigid_move: When True, permits rigid-body coordinate moves.

        Returns:
            Sorted list of canonical 0-based atom indices.
        """
        obj = self.assert_current(sid, allow_rigid_move=allow_rigid_move)
        visible = self.preview_object[1] if self.preview_object and self.preview_object[0] == sid else obj
        scope = f"%{obj}" if visible == obj else f"(%{obj} or %{visible})"
        atoms = cmd.get_model(f"({selection or 'none'}) and {scope}", state=1).atom
        mapping = self.atom_maps[sid]
        if any(int(atom.id) not in mapping for atom in atoms):
            raise ValueError("选择包含未映射原子，请刷新输入。")
        return sorted({mapping[int(atom.id)] for atom in atoms})

    def selected_indices_for_scope(
        self,
        sid: str,
        expression: str,
        scope: str = "residue",
        allow_rigid_move: bool = True,
    ) -> list[int]:
        """Resolve a PyMOL selection expression expanded by ``scope`` to sorted 0-based indices.

        Uses the exact same scope expansion (``"atom"``, ``"residue"``, ``"chain"``) as
        :meth:`inspect_selection_live` so displayed chips and click-to-remove act on
        identical atom indices.
        """
        obj = self.assert_current(sid, allow_rigid_move=allow_rigid_move)
        expr = (expression or "").strip()
        if not expr or expr.lower() == "none":
            return []
        if expr == "sele" and "sele" not in cmd.get_names("selections"):
            return []
        query = self._scoped_selection_query(sid, obj, expr, scope=scope)
        atoms = cmd.get_model(query, state=1).atom
        mapping = self.atom_maps[sid]
        if any(int(atom.id) not in mapping for atom in atoms):
            raise ValueError("选择包含未映射原子，请刷新输入。")
        return sorted({mapping[int(atom.id)] for atom in atoms})

    def select_indices(
        self,
        sid: str,
        indices: Sequence[int],
        allow_rigid_move: bool = False,
    ) -> str:
        """Create and enable a PyMOL named selection for the given 0-based indices.

        Args:
            sid: Session ID.
            indices: Iterable of 0-based atom indices.
            allow_rigid_move: When True, permits rigid-body coordinate moves.

        Returns:
            The active PyMOL selection name.
        """
        obj = self.assert_current(sid, allow_rigid_move=allow_rigid_move)
        if self.preview_object and self.preview_object[0] == sid:
            obj = self.preview_object[1]
        reverse = {index: atom_id for atom_id, index in self.atom_maps[sid].items()}
        cmd.select_list(self.selection_name, obj, [reverse[i] for i in indices], mode="id", quiet=1)
        cmd.enable(self.selection_name)
        return self.selection_name

    def inspect_selection_live(
        self,
        sid: str,
        expression: str,
        scope: str = "residue",
    ) -> dict[str, Any]:
        """Inspect a live PyMOL selection without throwing on absent ``sele``.

        Expands the preview query by ``scope`` (``"atom"``, ``"residue"``, or ``"chain"``)
        so users immediately see the exact atom and residue count an edit will affect.

        Args:
            sid: Session ID or managed object key.
            expression: PyMOL selection expression (e.g. ``"sele"`` or ``"chain A"``).
            scope: Expansion scope (``"atom"``, ``"residue"``, or ``"chain"``).

        Returns:
            Dictionary with ``atom_count``, ``residue_count``, ``chains``, ``indices``,
            ``residues``, and ``summary``.
        """
        if not sid or sid not in self.objects:
            return _empty_selection_info()
        obj = self.objects[sid]
        if obj not in cmd.get_names("objects"):
            return _empty_selection_info()

        expr = (expression or "").strip()
        if not expr or expr.lower() == "none":
            return _empty_selection_info()
        if expr == "sele" and "sele" not in cmd.get_names("selections"):
            return _empty_selection_info()

        query = self._scoped_selection_query(sid, obj, expr, scope=scope)

        try:
            atoms = cmd.get_model(query, state=1).atom
        except Exception:
            return _empty_selection_info("选择表达式无效或为空")

        if not atoms:
            return _empty_selection_info()

        mapping = self.atom_maps.get(sid)
        if mapping is not None:
            indices = sorted({mapping[int(atom.id)] for atom in atoms if int(atom.id) in mapping})
            atom_count = len(indices)
        else:
            indices = []
            atom_count = len({int(atom.id) for atom in atoms})

        chains = sorted({str(getattr(atom, "chain", "")) for atom in atoms if str(getattr(atom, "chain", ""))})
        residue_keys = list(
            dict.fromkeys(
                (
                    str(getattr(atom, "chain", "")),
                    str(getattr(atom, "resi", "")),
                    str(getattr(atom, "resn", "")),
                )
                for atom in atoms
            )
        )
        residues = [
            f"{chain}:{resn}{resi}" if chain else f"{resn}{resi}"
            for chain, resi, resn in residue_keys
        ]
        residue_count = len(residues)
        chain_part = f" · 链 {'/'.join(chains)}" if chains else ""
        summary = f"{atom_count} 原子 · {residue_count} 残基{chain_part}"
        return {
            "atom_count": atom_count,
            "residue_count": residue_count,
            "chains": chains,
            "indices": indices,
            "residues": residues,
            "summary": summary,
        }

    def activate(self, sid: str) -> None:
        """Enable a single managed object and disable all other managed objects."""
        self.activate_many([sid])

    def activate_many(self, keys: Sequence[str]) -> None:
        """Enable multiple managed objects simultaneously for visual comparison.

        Non-RFD4 user objects in PyMOL are left untouched.

        Args:
            keys: Sequence of session IDs or local keys to enable.
        """
        wanted = set(keys)
        existing = set(cmd.get_names("objects"))
        with display_updates(cmd):
            for key, obj in self.objects.items():
                if obj in existing:
                    (cmd.enable if key in wanted else cmd.disable)(obj)

    def _resolve_object_for_align(self, key: str, existing: set[str]) -> str:
        if key in self.local_objects:
            obj = self.objects.get(key)
            if not obj or obj not in existing:
                raise ValueError("当前 PyMOL 对象已删除，请重新打开结果。")
            if key in self.topology_signatures or key in self.ref_coords or key in self.signatures:
                return self.assert_current(key, allow_rigid_move=True)
            return obj
        return self.assert_current(key, allow_rigid_move=True)

    @staticmethod
    def _align_with_fallback(copy_name: str, target_obj: str) -> Any:
        attempts = (
            (f"({copy_name}) and name CA", f"({target_obj}) and name CA"),
            (f"({copy_name}) and polymer", f"({target_obj}) and polymer"),
            (f"model {copy_name}", f"model {target_obj}"),
        )
        last_error: Optional[Exception] = None
        for mobile_sel, target_sel in attempts:
            try:
                result = cmd.align(mobile_sel, target_sel)
                if isinstance(result, (tuple, list)) and len(result) > 1 and result[1] == 0:
                    last_error = ValueError("对齐未匹配到原子。")
                    continue
                return result
            except Exception as error:
                last_error = error
        raise last_error or ValueError("无法对齐所选结构。")

    def align_batch(
        self,
        mobile_keys: Sequence[str],
        target_key: str,
        group_name: str = "rfd4_compare",
    ) -> list[tuple[str, str, float]]:
        """Create aligned comparison copies of multiple structures onto a target.

        Tries CA alignment first, falling back to polymer and then all-atom alignment.
        Copies are colored distinctly, grouped under ``group_name``, and enabled
        alongside the target.

        Args:
            mobile_keys: Keys (session IDs or local preview keys) to align.
            target_key: Reference key to align onto.
            group_name: PyMOL group name for the created comparison copies.

        Returns:
            List of ``(key, copy_name, rmsd)`` tuples.
        """
        existing = set(cmd.get_names("objects"))
        target_obj = self._resolve_object_for_align(target_key, existing)
        aligned: list[tuple[str, str, float]] = []

        with display_updates(cmd):
            for key, obj in self.objects.items():
                if obj in existing:
                    (cmd.enable if key == target_key else cmd.disable)(obj)

            color_index = 0
            for key in mobile_keys:
                if key == target_key:
                    continue
                mobile_obj = self._resolve_object_for_align(key, existing)
                suffix = mobile_obj[5:] if mobile_obj.lower().startswith("rfd4_") else mobile_obj
                copy_base = _sanitize_object_name(f"cmp_{suffix}", prefix="rfd4")
                copy_name = cmd.get_unused_name(copy_base)
                cmd.create(copy_name, "model " + mobile_obj, source_state=1, target_state=1, zoom=0, quiet=1)
                try:
                    result = self._align_with_fallback(copy_name, target_obj)
                except Exception:
                    cmd.delete(copy_name)
                    raise
                rmsd = float(result[0]) if isinstance(result, (tuple, list)) and result else float(result)
                color = _COMPARE_PALETTE[color_index % len(_COMPARE_PALETTE)]
                color_index += 1
                cmd.color(color, "(model %s) and elem C" % copy_name)
                if group_name:
                    _group_object(group_name, copy_name)
                cmd.enable(copy_name)
                aligned.append((key, copy_name, rmsd))
            cmd.enable(target_obj)

        return aligned

    def align_to_cif_snapshot(
        self,
        mobile_keys: Sequence[str],
        target_cif: str,
        target_label: Optional[str] = None,
        group_name: str = "rfd4_compare",
    ) -> list[tuple[str, str, float]]:
        """Align ``mobile_keys`` against an exact CIF revision snapshot.

        Loads ``target_cif`` as a cached local reference object under ``group_name``
        so comparisons stay anchored to the exact input revision even if the live
        input session was edited later.

        Args:
            mobile_keys: Keys (session IDs or local preview keys) to align.
            target_cif: Exact CIF text of the reference revision snapshot.
            target_label: Optional human-readable label for the reference object.
            group_name: PyMOL group name for the reference and comparison copies.

        Returns:
            List of ``(key, copy_name, rmsd)`` tuples.
        """
        if not target_cif or not str(target_cif).strip():
            raise ValueError("参考结构 CIF 快照为空，无法对齐。")
        cif_digest = hashlib.sha256(target_cif.encode("utf-8")).hexdigest()[:12]
        snap_key = f"snapshot:{cif_digest}"
        self.load_local_cif(
            snap_key,
            target_cif,
            label=target_label or f"ref_{cif_digest[:6]}",
            group=group_name,
        )
        return self.align_batch(mobile_keys, snap_key, group_name=group_name)

    def compare(self, result_sid: str, input_sid: str) -> tuple[str, Any]:
        """Create one CA-aligned comparison copy of ``result_sid`` onto ``input_sid``."""
        mobile = self.assert_current(result_sid, allow_rigid_move=True)
        target = self.assert_current(input_sid, allow_rigid_move=True)
        copy = cmd.get_unused_name("rfd4_compare")
        cmd.create(copy, "model " + mobile, source_state=1, target_state=1)
        cmd.enable(target)
        try:
            result = cmd.align("(%s) and name CA" % copy, "(%s) and name CA" % target)
        except Exception:
            cmd.delete(copy)
            raise
        return copy, result
