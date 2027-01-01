#!/usr/bin/env python3
"""
AnthroCore Zero-Conflict Offline Face-Overlay Refitter
======================================================
Skin-tight surface-projection refitter for armor-based facial overlays
(e.g. Commonwealth Moisturizer's CMkz_FacialArmor) onto any custom adult
anthro race's head mesh.

Outputs a standalone, zero-conflict MO2 mod package:
  - <out_dir>/<esl_name>.esp                                (ESL-flagged ARMA-only)
  - <out_dir>/F4SE/Plugins/AnthroCore/headgear/<esl_name>.txt (runtime ARMA linker manifest)
  - <out_dir>/Meshes/AnthroCore/<mod_slug>/<race_slug>/*.nif

Zero ARMO overrides, zero edits to the source overlay plugin, and supports
per-race / per-shape blacklists (collapsing blacklisted shapes cleanly so
OMOD material swaps continue to resolve with zero engine errors).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import struct
import sys
from typing import Dict, List, Optional, Sequence, Set, Tuple

import numpy as np

from anthro_anatomy import (
    FO4_DATA_DEFAULT,
    VANILLA_EYE_Z,
    VANILLA_HEAD_Z_WORLD,
    VirtualAssetResolver,
    discover_races_in_plugin,
    extract_nif_vertices_headspace,
    segment_head_anatomy,
)
from fo4_nif_mesh import (
    NifFile,
    parse_trishape,
    rebuild_trishape_block,
)
from refit_headgear import (
    build_vertex_adjacency,
    bump_dnam_priority,
    chunked_nearest,
    detect_shape_z_offset,
    owner_and_local,
    pack_sub,
    scan_plugin_records_with_flags,
    slug,
    smooth_field,
    write_esl_arma_shard,
    write_nif_bytes,
    zstr,
)


def extract_head_surface_and_normals(nif_bytes: bytes) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Extract head-local vertices (N, 3), area-weighted outward vertex normals (N, 3), and triangles (M, 3)."""
    nf = NifFile(nif_bytes)
    all_v: List[np.ndarray] = []
    all_n: List[np.ndarray] = []
    all_t: List[np.ndarray] = []
    v_offset = 0

    for bi in range(len(nf.blocks)):
        bt = nf.block_type(bi)
        if bt not in ("BSTriShape", "BSSubIndexTriShape", "BSDynamicTriShape"):
            continue
        ts = parse_trishape(nf, bi)
        if not ts or not ts["verts"]:
            continue
        v = np.asarray(ts["verts"], dtype=np.float64)
        z_off = detect_shape_z_offset(nf, ts, v)
        v_local = v.copy()
        v_local[:, 2] -= z_off

        tris = np.asarray(ts.get("tris", []), dtype=np.int32)
        vn = np.zeros_like(v_local)
        if len(tris) > 0:
            p0 = v_local[tris[:, 0]]
            p1 = v_local[tris[:, 1]]
            p2 = v_local[tris[:, 2]]
            fn = np.cross(p1 - p0, p2 - p0)
            np.add.at(vn, tris[:, 0], fn)
            np.add.at(vn, tris[:, 1], fn)
            np.add.at(vn, tris[:, 2], fn)

        norms = np.linalg.norm(vn, axis=1, keepdims=True)
        bad = (norms[:, 0] < 1e-8)
        if np.any(bad):
            center = np.array([0.0, 0.0, float(np.median(v_local[:, 2]))])
            rad = v_local[bad] - center
            rlen = np.maximum(np.linalg.norm(rad, axis=1, keepdims=True), 1e-6)
            vn[bad] = rad / rlen
            norms = np.linalg.norm(vn, axis=1, keepdims=True)
        vn /= np.maximum(norms, 1e-8)

        center = np.array([0.0, 0.0, float(np.median(v_local[:, 2]))])
        if float(np.mean(np.sum((v_local - center) * vn, axis=1))) < 0.0:
            vn = -vn

        all_v.append(v_local)
        all_n.append(vn)
        if len(tris) > 0:
            all_t.append(tris + v_offset)
        v_offset += len(v_local)

    if not all_v:
        return (
            np.zeros((0, 3), dtype=np.float64),
            np.zeros((0, 3), dtype=np.float64),
            np.zeros((0, 3), dtype=np.int32),
        )
    tris_cat = np.vstack(all_t) if all_t else np.zeros((0, 3), dtype=np.int32)
    return np.vstack(all_v), np.vstack(all_n), tris_cat


def densify_surface_points(verts: np.ndarray, normals: np.ndarray, tris: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Include triangle centroids + edge midpoints so clearance checks never miss coarse head faces."""
    if len(tris) == 0:
        return verts, normals
    v0, v1, v2 = verts[tris[:, 0]], verts[tris[:, 1]], verts[tris[:, 2]]
    n0, n1, n2 = normals[tris[:, 0]], normals[tris[:, 1]], normals[tris[:, 2]]
    c_v = (v0 + v1 + v2) / 3.0
    m01_v = 0.5 * (v0 + v1)
    m12_v = 0.5 * (v1 + v2)
    m20_v = 0.5 * (v2 + v0)
    c_n = n0 + n1 + n2
    m01_n = n0 + n1
    m12_n = n1 + n2
    m20_n = n2 + n0
    all_v = np.vstack([verts, c_v, m01_v, m12_v, m20_v])
    all_n = np.vstack([normals, c_n, m01_n, m12_n, m20_n])
    all_n /= np.maximum(np.linalg.norm(all_n, axis=1, keepdims=True), 1e-8)
    return all_v, all_n


def _slice_half_widths(verts: np.ndarray, z_bins: np.ndarray) -> np.ndarray:
    """Measure front-facing face half-width |X| across horizontal Z slices."""
    front = verts[verts[:, 1] > 1.0]
    if len(front) < 20:
        front = verts
    widths = np.full(len(z_bins), 5.5, dtype=np.float64)
    for i, zb in enumerate(z_bins):
        band = front[(front[:, 2] >= zb - 1.2) & (front[:, 2] <= zb + 1.2)]
        if len(band) >= 6:
            widths[i] = float(np.percentile(np.abs(band[:, 0]), 94))
    # Fill any gaps by linear interpolation
    return widths


def raycast_front_triangles(
    q_xz: np.ndarray,
    tris_v0: np.ndarray,
    tris_e1: np.ndarray,
    tris_e2: np.ndarray,
    tris_n: np.ndarray,
    tri_xmin: np.ndarray,
    tri_xmax: np.ndarray,
    tri_zmin: np.ndarray,
    tri_zmax: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Exact ray-triangle intersection along -Y from (x, +50, z) onto the frontmost
    triangle of the target head mesh. Returns (hit_pts, hit_normals, hit_mask).
    """
    n_pts = len(q_xz)
    hit_p = np.zeros((n_pts, 3), dtype=np.float64)
    hit_n = np.zeros((n_pts, 3), dtype=np.float64)
    hit_ok = np.zeros(n_pts, dtype=bool)

    # Precompute 2D (X, Z) triangle edges for fast vectorized barycentric test
    v0x, v0y, v0z = tris_v0[:, 0], tris_v0[:, 1], tris_v0[:, 2]
    e1x, e1y, e1z = tris_e1[:, 0], tris_e1[:, 1], tris_e1[:, 2]
    e2x, e2y, e2z = tris_e2[:, 0], tris_e2[:, 1], tris_e2[:, 2]
    # 2D determinant in (X, Z): det = e1x * e2z - e1z * e2x
    det = e1x * e2z - e1z * e2x
    valid_tri = np.abs(det) > 1e-8
    inv_det = np.where(valid_tri, 1.0 / np.where(valid_tri, det, 1.0), 0.0)

    # Process in chunks to keep memory small
    chunk = 512
    for s in range(0, n_pts, chunk):
        e = min(s + chunk, n_pts)
        qx = q_xz[s:e, 0][:, None]  # (B, 1)
        qz = q_xz[s:e, 1][:, None]

        # AABB pre-filter in (X, Z)
        in_box = (
            valid_tri[None, :]
            & (qx >= tri_xmin[None, :] - 1e-5)
            & (qx <= tri_xmax[None, :] + 1e-5)
            & (qz >= tri_zmin[None, :] - 1e-5)
            & (qz <= tri_zmax[None, :] + 1e-5)
        )
        # Barycentric coords for all (B, T) pairs that pass AABB
        b_idx, t_idx = np.nonzero(in_box)
        if len(b_idx) == 0:
            continue

        dx = qx[b_idx, 0] - v0x[t_idx]
        dz = qz[b_idx, 0] - v0z[t_idx]
        u = (dx * e2z[t_idx] - dz * e2x[t_idx]) * inv_det[t_idx]
        v = (e1x[t_idx] * dz - e1z[t_idx] * dx) * inv_det[t_idx]
        inside = (u >= -1e-4) & (v >= -1e-4) & ((u + v) <= 1.0 + 1e-4)
        if not np.any(inside):
            continue

        b_hit = b_idx[inside]
        t_hit = t_idx[inside]
        u_hit = u[inside]
        v_hit = v[inside]
        y_hit = v0y[t_hit] + u_hit * e1y[t_hit] + v_hit * e2y[t_hit]

        # Pick frontmost (largest Y) hit per ray in chunk
        best_y = np.full(e - s, -1e9, dtype=np.float64)
        best_t = np.full(e - s, -1, dtype=np.int32)
        for bi_loc, ti_loc, yh in zip(b_hit, t_hit, y_hit):
            if yh > best_y[bi_loc]:
                best_y[bi_loc] = yh
                best_t[bi_loc] = ti_loc

        found = best_t >= 0
        if np.any(found):
            gi = np.nonzero(found)[0] + s
            bt = best_t[found]
            hit_p[gi, 0] = q_xz[gi, 0]
            hit_p[gi, 1] = best_y[found]
            hit_p[gi, 2] = q_xz[gi, 1]
            hit_n[gi] = tris_n[bt]
            hit_ok[gi] = True

    return hit_p, hit_n, hit_ok


def compute_island_jaw_mask(
    n_verts: int,
    tris: np.ndarray,
    src_jaw_delta: Optional[np.ndarray],
    thresh: float = 0.35,
) -> Optional[np.ndarray]:
    """
    Classify each connected mesh island as lower-jaw (True) or upper-face (False)
    using the source .tri's JawOpen morph so upper/lower droplets never bridge
    across the mouth opening.
    """
    if src_jaw_delta is None or len(src_jaw_delta) != n_verts or len(tris) == 0:
        return None
    mag = np.linalg.norm(src_jaw_delta, axis=1)
    if float(np.max(mag)) < thresh:
        return None

    parent = list(range(n_verts))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b, c in tris:
        ra, rb, rc = find(int(a)), find(int(b)), find(int(c))
        if ra != rb:
            parent[rb] = ra
        if ra != rc:
            parent[rc] = ra

    comp_verts: Dict[int, List[int]] = {}
    for i in range(n_verts):
        comp_verts.setdefault(find(i), []).append(i)

    is_lower = np.zeros(n_verts, dtype=bool)
    for idxs in comp_verts.values():
        arr = np.asarray(idxs, dtype=np.int32)
        if float(np.median(mag[arr])) >= thresh:
            is_lower[arr] = True
    return is_lower


def project_overlay_shape(
    v_orig: np.ndarray,
    tris: np.ndarray,
    human_v: np.ndarray,
    human_n: np.ndarray,
    human_t: np.ndarray,
    anthro_v: np.ndarray,
    anthro_n: np.ndarray,
    anthro_t: np.ndarray,
    anthro_seg: dict,
    anthro_eyes: Optional[np.ndarray] = None,
    surface_lift: float = 0.05,
    overlay_lower_mask: Optional[np.ndarray] = None,
    anthro_vert_lower_mask: Optional[np.ndarray] = None,
) -> Tuple[np.ndarray, dict]:
    """
    Project a soft 3D facial slime overlay onto a target anthro head mesh using
    exact ray-triangle surface projection while preserving each droplet's full
    3D dome profile (tucked rim -> rounded crest) without flattening.
    """
    if len(v_orig) == 0 or len(anthro_v) == 0 or len(anthro_t) == 0:
        return v_orig.copy(), {"pen_pct": 0.0, "min_clear": 0.0, "stretch_p50": 1.0, "stretch_p95": 1.0, "eye_pct": 0.0}

    # 1. Measure each vertex's EXACT signed height above the vanilla human face triangles
    #    (preserving both the tucked rim h < 0 and the rounded 3D dome h > 0!)
    h_front_mask = (human_n[:, 1] > -0.15) & (human_v[:, 1] > 0.0)
    hv_f = human_v[h_front_mask] if np.sum(h_front_mask) > 50 else human_v
    hn_f = human_n[h_front_mask] if np.sum(h_front_mask) > 50 else human_n

    # Build front-facing human triangle table for exact base height
    ht_v0 = human_v[human_t[:, 0]]
    ht_v1 = human_v[human_t[:, 1]]
    ht_v2 = human_v[human_t[:, 2]]
    ht_fn = np.cross(ht_v1 - ht_v0, ht_v2 - ht_v0)
    ht_fn /= np.maximum(np.linalg.norm(ht_fn, axis=1, keepdims=True), 1e-8)
    # Orient outward
    h_ctr = np.array([0.0, 0.0, float(np.median(human_v[:, 2]))])
    h_flip = np.sum((ht_v0 - h_ctr) * ht_fn, axis=1) < 0
    ht_fn[h_flip] = -ht_fn[h_flip]
    h_keep = (ht_fn[:, 1] > 0.02) & (((ht_v0[:, 1] + ht_v1[:, 1] + ht_v2[:, 1]) / 3.0) > 1.0)

    hv0, he1, he2, hfn = ht_v0[h_keep], (ht_v1 - ht_v0)[h_keep], (ht_v2 - ht_v0)[h_keep], ht_fn[h_keep]
    ht_xmin = np.minimum(np.minimum(hv0[:, 0], ht_v1[h_keep, 0]), ht_v2[h_keep, 0])
    ht_xmax = np.maximum(np.maximum(hv0[:, 0], ht_v1[h_keep, 0]), ht_v2[h_keep, 0])
    ht_zmin = np.minimum(np.minimum(hv0[:, 2], ht_v1[h_keep, 2]), ht_v2[h_keep, 2])
    ht_zmax = np.maximum(np.maximum(hv0[:, 2], ht_v1[h_keep, 2]), ht_v2[h_keep, 2])

    q_h, n_h, h_hit = raycast_front_triangles(v_orig[:, [0, 2]], hv0, he1, he2, hfn, ht_xmin, ht_xmax, ht_zmin, ht_zmax)
    if not np.all(h_hit):
        miss = ~h_hit
        hi, _ = chunked_nearest(v_orig[miss], hv_f)
        q_h[miss] = hv_f[hi]
        n_h[miss] = hn_f[hi]

    # Exact signed thickness above human skin (preserve full 3D droplet contour!)
    h_raw = np.sum((v_orig - q_h) * n_h, axis=1)
    h_eff = np.clip(h_raw + surface_lift, -0.06, 1.40)

    # 2. Anatomical (X, Z) mapping from human face to anthro face (excluding ears)
    z_bins = np.linspace(-6.0, 9.0, 16)
    wh = _slice_half_widths(hv_f, z_bins)

    a_front_mask = (
        (anthro_n[:, 1] > 0.05)
        & (anthro_v[:, 1] > 2.2)
        & ~((np.abs(anthro_v[:, 0]) > 4.5) & (anthro_v[:, 2] > 4.5))
    )
    av_f = anthro_v[a_front_mask] if np.sum(a_front_mask) > 50 else anthro_v
    an_f = anthro_n[a_front_mask] if np.sum(a_front_mask) > 50 else anthro_n
    wa = _slice_half_widths(av_f, z_bins)

    eye_z_a = float(anthro_seg.get("eye_z", VANILLA_EYE_Z))
    dz_eye = np.clip(eye_z_a - VANILLA_EYE_Z, -2.5, 2.5)
    z_mapped = q_h[:, 2] + dz_eye

    w_h_q = np.interp(q_h[:, 2], z_bins, wh)
    w_a_q = np.interp(z_mapped, z_bins, wa)
    x_scale = np.clip(w_a_q / np.maximum(w_h_q, 2.0), 0.50, 1.30)
    x_mapped = q_h[:, 0] * x_scale
    q_xz = np.column_stack([x_mapped, z_mapped])

    # 3. Exact ray-triangle intersection onto front-facing anthro head triangles (excluding ears)
    at_v0 = anthro_v[anthro_t[:, 0]]
    at_v1 = anthro_v[anthro_t[:, 1]]
    at_v2 = anthro_v[anthro_t[:, 2]]
    at_c = (at_v0 + at_v1 + at_v2) / 3.0
    at_fn = np.cross(at_v1 - at_v0, at_v2 - at_v0)
    at_fn /= np.maximum(np.linalg.norm(at_fn, axis=1, keepdims=True), 1e-8)
    a_ctr = np.array([0.0, 0.0, float(np.median(anthro_v[:, 2]))])
    a_flip = np.sum((at_c - a_ctr) * at_fn, axis=1) < 0
    at_fn[a_flip] = -at_fn[a_flip]
    # Also compute smooth interpolated normal per triangle centroid from vertex normals
    at_vn = anthro_n[anthro_t[:, 0]] + anthro_n[anthro_t[:, 1]] + anthro_n[anthro_t[:, 2]]
    at_vn /= np.maximum(np.linalg.norm(at_vn, axis=1, keepdims=True), 1e-8)

    a_keep = (
        (at_fn[:, 1] > 0.04)
        & (at_c[:, 1] > 2.2)
        & ~((np.abs(at_c[:, 0]) > 4.5) & (at_c[:, 2] > 4.5))
    )

    def _project_subset(sub_xz: np.ndarray, tri_mask: np.ndarray, vert_mask: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        if np.sum(tri_mask) < 10:
            tri_mask = a_keep
        if np.sum(vert_mask) < 10:
            vert_mask = a_front_mask
        sv0 = at_v0[tri_mask]
        se1 = (at_v1 - at_v0)[tri_mask]
        se2 = (at_v2 - at_v0)[tri_mask]
        svn = at_vn[tri_mask]
        sxmin = np.minimum(np.minimum(sv0[:, 0], at_v1[tri_mask, 0]), at_v2[tri_mask, 0])
        sxmax = np.maximum(np.maximum(sv0[:, 0], at_v1[tri_mask, 0]), at_v2[tri_mask, 0])
        szmin = np.minimum(np.minimum(sv0[:, 2], at_v1[tri_mask, 2]), at_v2[tri_mask, 2])
        szmax = np.maximum(np.maximum(sv0[:, 2], at_v1[tri_mask, 2]), at_v2[tri_mask, 2])

        qp, np_, hit = raycast_front_triangles(sub_xz, sv0, se1, se2, svn, sxmin, sxmax, szmin, szmax)
        if not np.all(hit):
            miss = ~hit
            sv_f = anthro_v[vert_mask]
            sn_f = anthro_n[vert_mask]
            a_xz = sv_f[:, [0, 2]]
            m_xz = sub_xz[miss]
            d2 = np.sum((m_xz[:, None, :] - a_xz[None, :, :]) ** 2, axis=2)
            nearest_m = np.argmin(d2, axis=1)
            qp[miss] = sv_f[nearest_m]
            np_[miss] = sn_f[nearest_m]
        return qp, np_

    if overlay_lower_mask is not None and anthro_vert_lower_mask is not None and len(anthro_vert_lower_mask) == len(anthro_v):
        tri_lower = (
            anthro_vert_lower_mask[anthro_t[:, 0]]
            & anthro_vert_lower_mask[anthro_t[:, 1]]
            & anthro_vert_lower_mask[anthro_t[:, 2]]
        )
        tri_upper = (
            ~anthro_vert_lower_mask[anthro_t[:, 0]]
            & ~anthro_vert_lower_mask[anthro_t[:, 1]]
            & ~anthro_vert_lower_mask[anthro_t[:, 2]]
        )
        q_a = np.zeros((len(q_xz), 3), dtype=np.float64)
        n_a = np.zeros((len(q_xz), 3), dtype=np.float64)
        up_idx = ~overlay_lower_mask
        lo_idx = overlay_lower_mask
        if np.any(up_idx):
            q_a[up_idx], n_a[up_idx] = _project_subset(q_xz[up_idx], a_keep & tri_upper, a_front_mask & ~anthro_vert_lower_mask)
        if np.any(lo_idx):
            # Shift lower-jaw query Z gently onto the opossum's lower-jaw Z band so droplets land right on the lower lip/chin
            lo_verts_f = anthro_v[a_front_mask & anthro_vert_lower_mask]
            lo_xz = q_xz[lo_idx].copy()
            if len(lo_verts_f) > 10:
                lo_z_top = float(np.percentile(lo_verts_f[:, 2], 95))
                lo_z_bot = float(np.percentile(lo_verts_f[:, 2], 5))
                # If human lower-lip droplets sit slightly above opossum's lower lip top, pull them down onto the lower lip
                ov_z_top = float(np.percentile(lo_xz[:, 1], 95))
                if ov_z_top > lo_z_top - 0.15:
                    lo_xz[:, 1] -= (ov_z_top - (lo_z_top - 0.15))
                lo_xz[:, 1] = np.clip(lo_xz[:, 1], lo_z_bot, lo_z_top)
            q_a[lo_idx], n_a[lo_idx] = _project_subset(lo_xz, a_keep & tri_lower, a_front_mask & anthro_vert_lower_mask)
    else:
        q_a, n_a = _project_subset(q_xz, a_keep, a_front_mask)

    # Smooth the normal & base surface gently across overlay topology so blobs stay soft and organic
    if len(tris) > 0:
        u_idx, v_idx, deg = build_vertex_adjacency(len(v_orig), tris)
        n_a = smooth_field(n_a, u_idx, v_idx, deg, iters=3, alpha=0.45)
        n_a /= np.maximum(np.linalg.norm(n_a, axis=1, keepdims=True), 1e-8)
        # Re-add exact 3D height profile h_eff along smooth normal
        v_new = q_a + h_eff[:, None] * n_a
        # Light topological smoothing on v_new (preserves soft rounded silhouette, kills faceting)
        v_new = smooth_field(v_new, u_idx, v_idx, deg, iters=2, alpha=0.25)
    else:
        v_new = q_a + h_eff[:, None] * n_a

    # 4. Gentle eyeball clearance guard (only for vertices actually touching the eyeball)
    eye_pct = 0.0
    if anthro_eyes is not None and len(anthro_eyes) > 0:
        e_idx, d_eye = chunked_nearest(v_new, anthro_eyes)
        eye_hit = d_eye < 0.20
        eye_pct = float(np.mean(eye_hit) * 100.0)
        if np.any(eye_hit):
            away = v_new[eye_hit] - anthro_eyes[e_idx[eye_hit]]
            alen = np.maximum(np.linalg.norm(away, axis=1, keepdims=True), 1e-6)
            v_new[eye_hit] = anthro_eyes[e_idx[eye_hit]] + (away / alen) * 0.20

    # 5. QA metrics
    final_idx, _ = chunked_nearest(v_new, anthro_v)
    final_clear = np.sum((v_new - anthro_v[final_idx]) * anthro_n[final_idx], axis=1)
    # Note: tucked rims intentionally have h < 0; report crest/body penetration (< -0.12)
    pen_pct = float(np.mean(final_clear < -0.12) * 100.0)
    min_c = float(np.min(final_clear))

    stretch_p50 = 1.0
    stretch_p95 = 1.0
    if len(tris) > 0:
        e0_o = np.linalg.norm(v_orig[tris[:, 1]] - v_orig[tris[:, 0]], axis=1)
        e1_o = np.linalg.norm(v_orig[tris[:, 2]] - v_orig[tris[:, 1]], axis=1)
        e2_o = np.linalg.norm(v_orig[tris[:, 0]] - v_orig[tris[:, 2]], axis=1)
        eo = np.concatenate([e0_o, e1_o, e2_o])

        e0_n = np.linalg.norm(v_new[tris[:, 1]] - v_new[tris[:, 0]], axis=1)
        e1_n = np.linalg.norm(v_new[tris[:, 2]] - v_new[tris[:, 1]], axis=1)
        e2_n = np.linalg.norm(v_new[tris[:, 0]] - v_new[tris[:, 2]], axis=1)
        en = np.concatenate([e0_n, e1_n, e2_n])

        valid_e = eo > 1e-4
        if np.any(valid_e):
            ratios = en[valid_e] / eo[valid_e]
            stretch_p50 = float(np.percentile(ratios, 50))
            stretch_p95 = float(np.percentile(ratios, 95))

    return v_new, {
        "pen_pct": pen_pct,
        "min_clear": min_c,
        "stretch_p50": stretch_p50,
        "stretch_p95": stretch_p95,
        "eye_pct": eye_pct,
    }


def refit_overlay_nif(
    nif_bytes: bytes,
    human_v: np.ndarray,
    human_n: np.ndarray,
    human_t: np.ndarray,
    anthro_v: np.ndarray,
    anthro_n: np.ndarray,
    anthro_t: np.ndarray,
    anthro_seg: dict,
    anthro_eyes: Optional[np.ndarray],
    blacklisted_shapes: Set[str],
    src_jaw_delta: Optional[np.ndarray] = None,
    anthro_vert_lower_mask: Optional[np.ndarray] = None,
) -> Tuple[bytes, Dict[str, dict]]:
    """Refit every TriShape inside an overlay NIF, collapsing any blacklisted shapes."""
    nf = NifFile(nif_bytes)
    qa_by_shape: Dict[str, dict] = {}

    for bi in range(len(nf.blocks)):
        bt = nf.block_type(bi)
        if bt not in ("BSTriShape", "BSSubIndexTriShape", "BSDynamicTriShape"):
            continue
        ts = parse_trishape(nf, bi)
        if not ts or not ts["verts"]:
            continue
        sname = ts.get("name", f"Shape_{bi}")
        v_raw = np.asarray(ts["verts"], dtype=np.float64)
        z_off = detect_shape_z_offset(nf, ts, v_raw)
        v_local = v_raw.copy()
        v_local[:, 2] -= z_off
        tris = np.asarray(ts.get("tris", []), dtype=np.int32)

        if sname.lower() in blacklisted_shapes:
            # Collapse safely inside head origin so OMOD material swaps still resolve cleanly
            v_out = np.zeros_like(v_raw)
            v_out[:, 2] = z_off - 40.0
            qa_by_shape[sname] = {"blacklisted": True}
        else:
            ov_lower = compute_island_jaw_mask(len(v_local), tris, src_jaw_delta)
            v_proj, qa = project_overlay_shape(
                v_local,
                tris,
                human_v,
                human_n,
                human_t,
                anthro_v,
                anthro_n,
                anthro_t,
                anthro_seg,
                anthro_eyes,
                overlay_lower_mask=ov_lower,
                anthro_vert_lower_mask=anthro_vert_lower_mask,
            )
            v_out = v_proj.copy()
            v_out[:, 2] += z_off
            qa["blacklisted"] = False
            qa_by_shape[sname] = qa

        nf.blocks[bi] = rebuild_trishape_block(ts, v_out.tolist())

    return write_nif_bytes(nf), qa_by_shape


def load_shape_blacklist(path: Optional[str], cli_entries: Sequence[str]) -> Dict[str, Set[str]]:
    """Load per-race (or '*' global) shape blacklist as {race_edid_lower: {shape_name_lower}}."""
    bl: Dict[str, Set[str]] = {}
    if path and os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        for rk, shapes in raw.items():
            bl.setdefault(rk.lower(), set()).update(s.lower() for s in shapes)
    for item in cli_entries:
        if ":" in item:
            rk, sn = item.split(":", 1)
            bl.setdefault(rk.strip().lower(), set()).add(sn.strip().lower())
        else:
            bl.setdefault("*", set()).add(item.strip().lower())
    return bl


def parse_tri_morphs(tri_bytes: bytes) -> Tuple[np.ndarray, Dict[str, np.ndarray]]:
    """Parse an FO4 FRTRI003 .tri file into (base_verts_f64, {morph_name: delta_f64})."""
    if not tri_bytes or not tri_bytes.startswith(b"FRTRI003"):
        return np.zeros((0, 3), dtype=np.float64), {}
    hdr = struct.unpack_from("<14I", tri_bytes, 8)
    n_verts, n_tris, n_quads, _, _, n_uv, _flags, n_morphs, _n_stat, n_stat_v = hdr[:10]
    p = 64
    base_v = np.frombuffer(tri_bytes, dtype="<f4", count=n_verts * 3, offset=p).reshape(n_verts, 3).astype(np.float64)
    p += n_verts * 12
    p += n_stat_v * 12
    p += n_tris * 12
    p += n_quads * 16
    p += n_uv * 8
    p += n_tris * 12
    p += n_quads * 16
    morphs: Dict[str, np.ndarray] = {}
    for _ in range(n_morphs):
        if p + 4 > len(tri_bytes):
            break
        slen = struct.unpack_from("<I", tri_bytes, p)[0]
        p += 4
        name = tri_bytes[p : p + slen].rstrip(b"\x00").decode("latin1", errors="ignore")
        p += slen
        scale = struct.unpack_from("<f", tri_bytes, p)[0]
        p += 4
        raw = np.frombuffer(tri_bytes, dtype="<i2", count=n_verts * 3, offset=p).reshape(n_verts, 3)
        p += n_verts * 6
        morphs[name] = raw.astype(np.float64) * float(scale)
    return base_v, morphs


def transfer_tri_morphs(
    src_tri_bytes: bytes,
    refit_verts_local: np.ndarray,
    race_head_v: np.ndarray,
    race_morphs: Dict[str, np.ndarray],
    overlay_lower_mask: Optional[np.ndarray] = None,
    race_vert_lower_mask: Optional[np.ndarray] = None,
) -> bytes:
    """
    Build a new FRTRI003 .tri file for a refitted overlay NIF by preserving the
    source .tri's topology/UVs and transferring all facial expression morphs
    (JawOpen, lips, cheeks, eyelids, etc.) from the target race's head .tri.
    Upper-face and lower-jaw islands are strictly matched to their own jaw
    partition so droplets follow the lower lip cleanly without bridging.
    """
    if not src_tri_bytes or not src_tri_bytes.startswith(b"FRTRI003"):
        return src_tri_bytes
    hdr = list(struct.unpack_from("<14I", src_tri_bytes, 8))
    n_verts, n_tris, n_quads, _, _, n_uv, _flags, _n_morphs, _n_stat, n_stat_v = hdr[:10]
    if n_verts != len(refit_verts_local) or len(race_head_v) == 0 or not race_morphs:
        return src_tri_bytes

    topo_start = 64 + n_verts * 12 + n_stat_v * 12
    topo_len = n_tris * 12 + n_quads * 16 + n_uv * 8 + n_tris * 12 + n_quads * 16
    topo_blob = src_tri_bytes[topo_start : topo_start + topo_len]

    k = min(6, len(race_head_v))
    n_pts = len(refit_verts_local)
    knn_idx = np.zeros((n_pts, k), dtype=np.int32)
    knn_w = np.zeros((n_pts, k), dtype=np.float64)

    def _fill_knn(ov_indices: np.ndarray, target_global_indices: np.ndarray) -> None:
        if len(ov_indices) == 0 or len(target_global_indices) == 0:
            return
        t_verts = race_head_v[target_global_indices]
        kk = min(k, len(t_verts))
        chunk = 512
        for s in range(0, len(ov_indices), chunk):
            e = min(s + chunk, len(ov_indices))
            sub = ov_indices[s:e]
            diff = refit_verts_local[sub, None, :] - t_verts[None, :, :]
            d2 = np.sum(diff * diff, axis=2)
            part = np.argpartition(d2, kk - 1, axis=1)[:, :kk]
            rows = np.arange(e - s)[:, None]
            pd2 = d2[rows, part]
            w = 1.0 / (np.sqrt(np.maximum(pd2, 1e-8)) + 0.05)
            w /= np.maximum(np.sum(w, axis=1, keepdims=True), 1e-12)
            knn_idx[sub, :kk] = target_global_indices[part]
            knn_w[sub, :kk] = w

    if (
        overlay_lower_mask is not None
        and race_vert_lower_mask is not None
        and len(overlay_lower_mask) == n_pts
        and len(race_vert_lower_mask) == len(race_head_v)
    ):
        up_ov = np.nonzero(~overlay_lower_mask)[0]
        lo_ov = np.nonzero(overlay_lower_mask)[0]
        up_tg = np.nonzero(~race_vert_lower_mask)[0]
        lo_tg = np.nonzero(race_vert_lower_mask)[0]
        _fill_knn(up_ov, up_tg if len(up_tg) >= k else np.arange(len(race_head_v)))
        _fill_knn(lo_ov, lo_tg if len(lo_tg) >= k else np.arange(len(race_head_v)))
    else:
        _fill_knn(np.arange(n_pts), np.arange(len(race_head_v)))

    morph_items = list(race_morphs.items())
    hdr[7] = len(morph_items)
    hdr[8] = 0  # stat morphs = 0
    hdr[9] = 0  # stat verts = 0

    out = bytearray()
    out += b"FRTRI003"
    out += struct.pack("<14I", *hdr)
    out += refit_verts_local.astype("<f4").tobytes()
    out += topo_blob

    for mname, rdelta in morph_items:
        if len(rdelta) != len(race_head_v):
            odelta = np.zeros((n_pts, 3), dtype=np.float64)
        else:
            # Interpolate morph delta across K nearest race head vertices
            odelta = np.sum(knn_w[:, :, None] * rdelta[knn_idx], axis=1)
        max_abs = float(np.max(np.abs(odelta))) if len(odelta) else 0.0
        scale = (max_abs / 32767.0) if max_abs > 1e-6 else 0.0
        if scale > 0.0:
            q = np.clip(np.round(odelta / scale), -32767, 32767).astype("<i2")
        else:
            q = np.zeros((n_pts, 3), dtype="<i2")
        nb = mname.encode("latin1") + b"\x00"
        out += struct.pack("<I", len(nb))
        out += nb
        out += struct.pack("<f", scale)
        out += q.tobytes()

    return bytes(out)


def build_face_overlay_patch(
    overlay_esp: str,
    armo_edid: str,
    race_esps: Sequence[str],
    out_dir: str,
    esl_stem: str,
    mod_slug: str,
    fo4_data: str = FO4_DATA_DEFAULT,
    extra_asset_dirs: Sequence[str] = (),
    race_filter: Optional[Set[str]] = None,
    blacklist: Optional[Dict[str, Set[str]]] = None,
    refit_hdpt: bool = False,
) -> dict:
    blacklist = blacklist or {}
    overlay_dir = os.path.dirname(os.path.abspath(overlay_esp))
    overlay_plugin = os.path.basename(overlay_esp)

    search_dirs = [overlay_dir] + list(extra_asset_dirs) + [os.path.dirname(os.path.abspath(p)) for p in race_esps] + [fo4_data]
    # Deduplicate preserving order
    seen_dirs: Set[str] = set()
    uniq_dirs: List[str] = []
    for d in search_dirs:
        dl = os.path.normcase(os.path.abspath(d))
        if dl not in seen_dirs and os.path.isdir(d):
            seen_dirs.add(dl)
            uniq_dirs.append(d)

    resolver = VirtualAssetResolver(uniq_dirs)

    # Load vanilla human head reference meshes (F and M)
    hum_f_bytes = resolver.read_bytes("meshes\\actors\\character\\characterassets\\basefemalehead.nif")
    hum_m_bytes = resolver.read_bytes("meshes\\actors\\character\\characterassets\\basemalehead.nif")
    if not hum_f_bytes or not hum_m_bytes:
        raise FileNotFoundError("Could not locate vanilla BaseFemaleHead.nif / BaseMaleHead.nif in Fallout 4 Data")
    hum_v_f, hum_n_f, hum_t_f = extract_head_surface_and_normals(hum_f_bytes)
    hum_v_m, hum_n_m, hum_t_m = extract_head_surface_and_normals(hum_m_bytes)

    # Find target ARMO and its ARMA(s) inside overlay_esp
    ov_masters, ov_recs = scan_plugin_records_with_flags(overlay_esp, {b"ARMO", b"ARMA"})
    target_armo_fid = None
    target_armo_subs = None
    for fid, (_flags, subs) in ov_recs.get(b"ARMO", {}).items():
        ed = next((d.rstrip(b"\x00").decode("latin1") for t, d in subs if t == b"EDID"), "")
        if ed.lower() == armo_edid.lower():
            target_armo_fid = fid
            target_armo_subs = subs
            break
    if target_armo_fid is None or target_armo_subs is None:
        raise RuntimeError(f"ARMO '{armo_edid}' not found in {overlay_esp}")

    # Collect (indx, arma_fid) pairs from ARMO
    armo_armas: List[Tuple[int, int]] = []
    cur_indx = 0
    for t, d in target_armo_subs:
        if t == b"INDX" and len(d) >= 4:
            cur_indx = struct.unpack_from("<I", d, 0)[0]
        elif t == b"MODL" and len(d) >= 4:
            armo_armas.append((cur_indx, struct.unpack_from("<I", d, 0)[0]))
    if not armo_armas:
        raise RuntimeError(f"ARMO '{armo_edid}' has no ARMA model entries")

    # Discover target races and group female/male fingerprints per race
    race_groups: Dict[Tuple[str, str], Dict[str, object]] = {}
    for resp in race_esps:
        rplugin = os.path.basename(resp)
        for fp in discover_races_in_plugin(resp, resolver):
            if race_filter and fp.race_edid.lower() not in race_filter:
                continue
            key = (rplugin, fp.race_edid)
            grp = race_groups.setdefault(key, {"plugin": rplugin, "edid": fp.race_edid, "form_id": fp.form_id, "female": None, "male": None})
            grp[fp.gender.lower()] = fp
    if not race_groups:
        raise RuntimeError("No matching custom races discovered")

    os.makedirs(out_dir, exist_ok=True)
    esl_filename = f"{esl_stem}.esp"
    esl_path = os.path.join(out_dir, esl_filename)
    manifest_dir = os.path.join(out_dir, "F4SE", "Plugins", "AnthroCore", "headgear")
    os.makedirs(manifest_dir, exist_ok=True)
    manifest_path = os.path.join(manifest_dir, f"{esl_stem}.txt")

    masters_ordered: List[str] = ["Fallout4.esm"]
    if overlay_plugin not in masters_ordered:
        masters_ordered.append(overlay_plugin)
    for rplugin, _redid in race_groups.keys():
        if rplugin not in masters_ordered:
            masters_ordered.append(rplugin)

    def master_idx(name: str) -> int:
        for i, m in enumerate(masters_ordered):
            if m.lower() == name.lower():
                return i
        masters_ordered.append(name)
        return len(masters_ordered) - 1

    arma_specs: List[dict] = []
    qa_summary: Dict[str, dict] = {}

    _, armo_local = owner_and_local(target_armo_fid, ov_masters, overlay_plugin)

    for (rplugin, redid), grp in race_groups.items():
        rslug = slug(redid)
        bl_set = set(blacklist.get("*", set())) | set(blacklist.get(redid.lower(), set()))
        fp_f = grp.get("female")
        fp_m = grp.get("male")

        # Load race head & eye meshes
        f_head_bytes = resolver.read_bytes("meshes\\" + fp_f.head_nif.lstrip("\\/")) if (fp_f and fp_f.head_nif) else None
        m_head_bytes = resolver.read_bytes("meshes\\" + fp_m.head_nif.lstrip("\\/")) if (fp_m and fp_m.head_nif) else None
        if not f_head_bytes and not m_head_bytes:
            print(f"[SKIP] {redid}: no head NIFs readable")
            continue
        if not f_head_bytes:
            f_head_bytes = m_head_bytes
        if not m_head_bytes:
            m_head_bytes = f_head_bytes

        av_f, an_f, at_f = extract_head_surface_and_normals(f_head_bytes)
        av_m, an_m, at_m = extract_head_surface_and_normals(m_head_bytes)
        seg_f = segment_head_anatomy(av_f)
        seg_m = segment_head_anatomy(av_m)

        eyes_f = None
        if fp_f and fp_f.eyes_nif:
            eb = resolver.read_bytes("meshes\\" + fp_f.eyes_nif.lstrip("\\/"))
            if eb:
                eyes_f = extract_nif_vertices_headspace(eb)[0]
        eyes_m = None
        if fp_m and fp_m.eyes_nif:
            eb = resolver.read_bytes("meshes\\" + fp_m.eyes_nif.lstrip("\\/"))
            if eb:
                eyes_m = extract_nif_vertices_headspace(eb)[0]

        qa_summary[redid] = {}

        for indx, arma_fid in armo_armas:
            if arma_fid not in ov_recs.get(b"ARMA", {}):
                continue
            _aflags, asubs = ov_recs[b"ARMA"][arma_fid]
            aedid = next((d.rstrip(b"\x00").decode("latin1") for t, d in asubs if t == b"EDID"), f"ARMA_{arma_fid:08X}")
            mod2 = next((d.rstrip(b"\x00").decode("latin1") for t, d in asubs if t == b"MOD2"), "")
            mod3 = next((d.rstrip(b"\x00").decode("latin1") for t, d in asubs if t == b"MOD3"), "")

            new_mod2 = mod2
            new_mod3 = mod3

            if mod3:
                src_bytes = resolver.read_bytes("meshes\\" + mod3.lstrip("\\/"))
                if src_bytes:
                    out_bytes, qa_f = refit_overlay_nif(
                        src_bytes, hum_v_f, hum_n_f, hum_t_f, av_f, an_f, at_f, seg_f, eyes_f, bl_set
                    )
                    rel_nif = os.path.join("AnthroCore", mod_slug, rslug, os.path.basename(mod3))
                    dst_nif = os.path.join(out_dir, "Meshes", rel_nif)
                    os.makedirs(os.path.dirname(dst_nif), exist_ok=True)
                    with open(dst_nif, "wb") as f:
                        f.write(out_bytes)
                    new_mod3 = rel_nif
                    qa_summary[redid]["female"] = qa_f

            if mod2:
                src_bytes = resolver.read_bytes("meshes\\" + mod2.lstrip("\\/"))
                if src_bytes:
                    out_bytes, qa_m = refit_overlay_nif(
                        src_bytes, hum_v_m, hum_n_m, hum_t_m, av_m, an_m, at_m, seg_m, eyes_m, bl_set
                    )
                    rel_nif = os.path.join("AnthroCore", mod_slug, rslug, os.path.basename(mod2))
                    dst_nif = os.path.join(out_dir, "Meshes", rel_nif)
                    os.makedirs(os.path.dirname(dst_nif), exist_ok=True)
                    with open(dst_nif, "wb") as f:
                        f.write(out_bytes)
                    new_mod2 = rel_nif
                    qa_summary[redid]["male"] = qa_m

            arma_specs.append({
                "edid": f"AC_{mod_slug}_{rslug}_{aedid}",
                "races": [(rplugin, int(grp["form_id"]) & 0x00FFFFFF, redid)],
                "src_arma_subs": asubs,
                "src_arma_masters": ov_masters,
                "src_arma_plugin": overlay_plugin,
                "rel_m": new_mod2,
                "rel_f": new_mod3,
                "linked_armos": [(overlay_plugin, armo_local, indx)],
            })

        # Optional: refit HDPT facial headparts (MODL NIF + matching .tri expression morphs) for single-race packs
        if refit_hdpt and len(race_groups) == 1:
            _, ov_hdpt_recs = scan_plugin_records_with_flags(overlay_esp, {b"HDPT"})
            seen_hdpt_nifs: Set[str] = set()
            race_tri_f_bytes = resolver.read_bytes("meshes\\" + fp_f.head_tri.lstrip("\\/")) if (fp_f and fp_f.head_tri) else None
            race_tri_m_bytes = resolver.read_bytes("meshes\\" + fp_m.head_tri.lstrip("\\/")) if (fp_m and fp_m.head_tri) else None
            race_tri_f_v, race_morphs_f = parse_tri_morphs(race_tri_f_bytes) if race_tri_f_bytes else (av_f, {})
            race_tri_m_v, race_morphs_m = parse_tri_morphs(race_tri_m_bytes) if race_tri_m_bytes else (av_m, {})
            hdpt_qa: Dict[str, dict] = {}
            for _hfid, (_hflags, hsubs) in ov_hdpt_recs.get(b"HDPT", {}).items():
                modl = next((d.rstrip(b"\x00").decode("latin1") for t, d in hsubs if t == b"MODL"), "")
                if not modl or modl.lower() in seen_hdpt_nifs:
                    continue
                seen_hdpt_nifs.add(modl.lower())
                src_nif = resolver.read_bytes("meshes\\" + modl.lstrip("\\/"))
                if not src_nif:
                    continue
                bn = os.path.basename(modl).lower()
                is_male = bn.startswith("m")
                hv, hn, ht = (hum_v_m, hum_n_m, hum_t_m) if is_male else (hum_v_f, hum_n_f, hum_t_f)
                av_t, an_t, at_t, seg_t, eyes_t = (av_m, an_m, at_m, seg_m, eyes_m) if is_male else (av_f, an_f, at_f, seg_f, eyes_f)
                rmorphs = race_morphs_m if (is_male and race_morphs_m) else race_morphs_f
                rtri_v = race_tri_m_v if (is_male and len(race_tri_m_v) > 0) else race_tri_f_v

                tri_rel = os.path.splitext(modl)[0] + ".tri"
                src_tri = resolver.read_bytes("meshes\\" + tri_rel.lstrip("\\/"))
                src_jaw_delta = None
                if src_tri:
                    _, src_morphs = parse_tri_morphs(src_tri)
                    src_jaw_delta = src_morphs.get("JawOpen")

                race_jaw_delta = rmorphs.get("JawOpen") if rmorphs else None
                race_lower_mask = (
                    (np.linalg.norm(race_jaw_delta, axis=1) >= 0.35)
                    if (race_jaw_delta is not None and len(race_jaw_delta) == len(av_t))
                    else None
                )

                out_nif, qh = refit_overlay_nif(
                    src_nif, hv, hn, ht, av_t, an_t, at_t, seg_t, eyes_t, bl_set,
                    src_jaw_delta=src_jaw_delta,
                    anthro_vert_lower_mask=race_lower_mask,
                )
                dst_nif = os.path.join(out_dir, "Meshes", modl.lstrip("\\/"))
                os.makedirs(os.path.dirname(dst_nif), exist_ok=True)
                with open(dst_nif, "wb") as f:
                    f.write(out_nif)
                hdpt_qa[bn] = qh

                # Transfer all race facial expression morphs into matching .tri with strict jaw partitioning!
                if src_tri and rmorphs:
                    nf_out = NifFile(out_nif)
                    for bi in range(len(nf_out.blocks)):
                        if nf_out.block_type(bi) in ("BSTriShape", "BSSubIndexTriShape", "BSDynamicTriShape"):
                            ts_o = parse_trishape(nf_out, bi)
                            v_o = np.asarray(ts_o["verts"], dtype=np.float64)
                            v_o[:, 2] -= detect_shape_z_offset(nf_out, ts_o, v_o)
                            tris_o = np.asarray(ts_o.get("tris", []), dtype=np.int32)
                            ov_lower_o = compute_island_jaw_mask(len(v_o), tris_o, src_jaw_delta)
                            rt_v_use = rtri_v if len(rtri_v) > 0 else av_t
                            rt_lo_use = (
                                (np.linalg.norm(race_jaw_delta, axis=1) >= 0.35)
                                if (race_jaw_delta is not None and len(race_jaw_delta) == len(rt_v_use))
                                else None
                            )
                            out_tri = transfer_tri_morphs(
                                src_tri, v_o, rt_v_use, rmorphs,
                                overlay_lower_mask=ov_lower_o,
                                race_vert_lower_mask=rt_lo_use,
                            )
                            dst_tri = os.path.join(out_dir, "Meshes", tri_rel.lstrip("\\/"))
                            with open(dst_tri, "wb") as f:
                                f.write(out_tri)
                            break
            qa_summary[redid]["hdpt"] = hdpt_qa

    esl_path, manifest_links = write_esl_arma_shard(out_dir, esl_filename, arma_specs)
    manifest_lines = [
        f"# AnthroCore zero-conflict face-overlay ARMA linker manifest ({overlay_plugin} -> {armo_edid})",
        "# Format: armo_plugin|armo_local_hex|indx|arma_plugin|arma_local_hex",
    ]
    for ap, al, ix, ep, arl in manifest_links:
        manifest_lines.append(f"{ap}|{al:08X}|{ix}|{ep}|{arl:08X}")
    with open(manifest_path, "w", encoding="utf-8") as f:
        f.write("\n".join(manifest_lines) + "\n")

    return {
        "esl_path": esl_path,
        "manifest_path": manifest_path,
        "arma_count": len(arma_specs),
        "qa": qa_summary,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="AnthroCore zero-conflict face-overlay refitter")
    ap.add_argument("--overlay-esp", required=True, help="Source overlay plugin (e.g. ComMoisturizer.esp)")
    ap.add_argument("--armo-edid", default="CMkz_FacialArmor", help="Target ARMO EditorID to refit")
    ap.add_argument("--race-esp", action="append", required=True, help="Custom race plugin(s)")
    ap.add_argument("--out-dir", required=True, help="Standalone output mod directory")
    ap.add_argument("--esl-stem", default="AnthroCore_ComMoisturizerRefits", help="Output ESL & manifest stem")
    ap.add_argument("--mod-slug", default="ComMoisturizer", help="Mesh subfolder slug under Meshes/AnthroCore/")
    ap.add_argument("--fo4-data", default=FO4_DATA_DEFAULT, help="Fallout 4 Data directory")
    ap.add_argument("--asset-dir", action="append", default=[], help="Extra asset search directories")
    ap.add_argument("--race-filter", action="append", default=[], help="Only refit specific race EditorID(s)")
    ap.add_argument("--blacklist-json", default=None, help="JSON file mapping race_edid -> [shape_names]")
    ap.add_argument("--blacklist-shape", action="append", default=[], help="Blacklist shape as RaceEDID:ShapeName or ShapeName")
    ap.add_argument("--refit-hdpt", action="store_true", help="Also refit HDPT facial headparts + transfer .tri expression morphs (single-race)")
    args = ap.parse_args()

    rfilter = {r.lower() for r in args.race_filter} if args.race_filter else None
    bl = load_shape_blacklist(args.blacklist_json, args.blacklist_shape)

    res = build_face_overlay_patch(
        overlay_esp=args.overlay_esp,
        armo_edid=args.armo_edid,
        race_esps=args.race_esp,
        out_dir=args.out_dir,
        esl_stem=args.esl_stem,
        mod_slug=args.mod_slug,
        fo4_data=args.fo4_data,
        extra_asset_dirs=args.asset_dir,
        race_filter=rfilter,
        blacklist=bl,
        refit_hdpt=args.refit_hdpt,
    )

    print(f"AnthroCore Face-Overlay Refit complete: ARMAs={res['arma_count']}")
    print(f"  ESL      -> {res['esl_path']}")
    print(f"  Manifest -> {res['manifest_path']}")
    for race_edid, sexes in res["qa"].items():
        print(f"  [{race_edid}]")
        for sex, shapes in sexes.items():
            if sex == "hdpt":
                print(f"    hdpt ({len(shapes)} NIF+TRI pairs refitted with full race expression morphs)")
                continue
            for sname, st in shapes.items():
                if st.get("blacklisted"):
                    print(f"    {sex:6s} {sname:12s} : BLACKLISTED (collapsed)")
                else:
                    print(
                        f"    {sex:6s} {sname:12s} : pen={st['pen_pct']:5.2f}% "
                        f"minClear={st['min_clear']:+.3f} "
                        f"stretch_p50={st['stretch_p50']:.2f}x p95={st['stretch_p95']:.2f}x "
                        f"eye_overlap={st['eye_pct']:4.1f}%"
                    )


if __name__ == "__main__":
    main()
