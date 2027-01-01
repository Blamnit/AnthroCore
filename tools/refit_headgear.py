#!/usr/bin/env python3
"""
AnthroCore — Zero-Config, Race-Agnostic Headgear, Eyewear & Mask Refitter.

Powered by anthro_anatomy.py:
  - Discovers ANY custom playable anthro race(s) in any plugin with ZERO JSON configs.
  - Auto-classifies vanilla/DLC/modded headgear (Slots 30/31/46/47/48/49) into:
      1) eyewear     (glasses, goggles, shades)    -> exact eye-center alignment + bridge & cheek clearance
      2) mask        (bandanas, surgical masks)    -> snout-envelope forward projection + rear strap anchor
      3) hat         (open hats, caps, helmets)    -> crown dome fit + natural ear-base relief
      4) full_helmet (gas masks, hoods, full helm) -> crown + snout faceplate projection + capped ear clearance
  - Multi-shape cohesive refitting keeps small accessory shapes (glass lenses, helmet headlamps)
    welded to their parent frame/shell instead of floating or sinking.
  - Preserves 100% of original BGSM/texture paths & Material Swaps (ZERO texture redistribution),
    vertex colors, UVs, bone weights, and BSSubIndexTriShape segments.
  - Deduplicates refitted NIFs & ARMAs across races sharing identical head geometry (via ARMA
    Additional Races) and across items sharing the same source NIF (e.g. bandana recolors).
  - Emits ZERO-CONFLICT, ESL-flagged (0x0200) ARMA-only plugin(s) (auto-sharded <= 2000 ARMAs/ESL)
    plus a lightweight runtime manifest at F4SE/Plugins/AnthroCore/headgear/<name>.txt that
    AnthroCore.dll links cleanly into TESObjectARMO::modelArray at kGameDataReady — zero ARMO
    overrides, zero UFO4P/ECO/NEO/FallUI conflicts, zero localized .STRINGS corruption.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import struct
import sys
import time
import zlib
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

_TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)
from nif_tool import NifFile  # noqa: E402
from fo4_nif_mesh import parse_trishape, parse_skin_instance, parse_bone_data, rebuild_trishape_block  # noqa: E402
from anthro_anatomy import (  # noqa: E402
    AnatomicalFingerprint,
    FO4_DATA_DEFAULT,
    VANILLA_CROWN_Z,
    VANILLA_EYE_X,
    VANILLA_EYE_Y,
    VANILLA_EYE_Z,
    VANILLA_HEAD_Z_WORLD,
    VANILLA_NOSE_TIP_Y,
    VirtualAssetResolver,
    discover_races_in_plugin,
    extract_nif_vertices_headspace,
    parse_subrecords,
    segment_head_anatomy,
)

# FO4 Headgear biped slot bits (slotNum = 30 + bit)
SLOT_HEADTOP = 1 << 0   # Slot 30 (hats, helmets, hoods)
SLOT_HAIR = 1 << 1      # Slot 31 (full-cover hoods/helmets that hide hair)
SLOT_HEADBAND = 1 << 16 # Slot 46 (headbands, helmets)
SLOT_EYES = 1 << 17     # Slot 47 (glasses, goggles, shades)
SLOT_BEARD = 1 << 18    # Slot 48 (lower face / beard slot)
SLOT_MOUTH = 1 << 19    # Slot 49 (bandanas, respirators, gas masks)
HEADGEAR_SLOT_MASK = SLOT_HEADTOP | SLOT_HAIR | SLOT_HEADBAND | SLOT_EYES | SLOT_BEARD | SLOT_MOUTH

HUMAN_RACE_FID = 0x00013746
ARMOR_TYPE_POWER_KW = 0x0004D8A1
ARMO_FLAG_NON_PLAYABLE = 0x00000004
FO4_INTERNAL_VER = 131
MAX_ARMAS_PER_ESL = 2000  # Strict margin under FO4 ESL limit (0x800..0xFFF = 2048)

BETHESDA_GEAR_ESMS = (
    "Fallout4.esm",
    "DLCRobot.esm",
    "DLCworkshop01.esm",
    "DLCworkshop02.esm",
    "DLCworkshop03.esm",
    "DLCCoast.esm",
    "DLCNukaWorld.esm",
)

# ARMA 4-byte FormID subrecords that must be remapped to the target plugin's MAST table
ARMA_SINGLE_FID_TAGS = {b"MO2S", b"MO3S", b"NAM0", b"NAM1", b"NAM2", b"NAM3", b"SNDD", b"ONAM"}


def smoothstep(e0: float, e1: float, x: np.ndarray) -> np.ndarray:
    diff = e1 - e0
    t = np.clip((x - e0) / (diff if abs(diff) > 1e-6 else 1e-6), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def chunked_nearest(query_pts: np.ndarray, ref_pts: np.ndarray, chunk_size: int = 512) -> Tuple[np.ndarray, np.ndarray]:
    n_q = len(query_pts)
    best_idx = np.empty(n_q, dtype=np.int32)
    best_d2 = np.empty(n_q, dtype=np.float32)
    ref_norm2 = np.sum(ref_pts * ref_pts, axis=1)[None, :]
    for s in range(0, n_q, chunk_size):
        q = query_pts[s:s + chunk_size]
        q_norm2 = np.sum(q * q, axis=1, keepdims=True)
        d2 = np.maximum(q_norm2 + ref_norm2 - 2.0 * (q @ ref_pts.T), 0.0)
        idx = np.argmin(d2, axis=1)
        best_idx[s:s + chunk_size] = idx
        best_d2[s:s + chunk_size] = d2[np.arange(len(q)), idx]
    return best_idx, best_d2


def build_vertex_adjacency(num_verts: int, tris: np.ndarray):
    if len(tris) == 0:
        return np.empty(0, dtype=np.int32), np.empty(0, dtype=np.int32), np.ones(num_verts, dtype=np.float32)
    t = np.asarray(tris, dtype=np.int32)
    u = np.concatenate([t[:, 0], t[:, 1], t[:, 2], t[:, 1], t[:, 2], t[:, 0]])
    v = np.concatenate([t[:, 1], t[:, 2], t[:, 0], t[:, 0], t[:, 1], t[:, 2]])
    deg = np.maximum(np.bincount(u, minlength=num_verts).astype(np.float32), 1.0)
    return u, v, deg


def smooth_field(field: np.ndarray, u: np.ndarray, v: np.ndarray, deg: np.ndarray, iters: int = 4, alpha: float = 0.5) -> np.ndarray:
    out = field.copy()
    if len(u) == 0:
        return out
    for _ in range(iters):
        acc = np.zeros_like(out)
        np.add.at(acc, u, out[v])
        out = (1.0 - alpha) * out + alpha * (acc / deg[:, None])
    return out


def write_nif_bytes(nf: NifFile) -> bytes:
    out = bytearray()
    out += nf.header_str
    out += struct.pack("<IBIII", nf.version, nf.endian, nf.user_version, len(nf.blocks), nf.user_version2)
    for es in nf.export_strings:
        out += struct.pack("<B", len(es)) + es
    out += struct.pack("<H", len(nf.block_types))
    for bt in nf.block_types:
        btb = bt.encode("latin1")
        out += struct.pack("<I", len(btb)) + btb
    out += struct.pack(f"<{len(nf.blocks)}H", *nf.block_type_indices)
    out += struct.pack(f"<{len(nf.blocks)}I", *[len(b) for b in nf.blocks])
    max_slen = max((len(s) for s in nf.strings), default=0)
    out += struct.pack("<II", len(nf.strings), max_slen)
    for s in nf.strings:
        sb = s.encode("latin1")
        out += struct.pack("<I", len(sb)) + sb
    out += struct.pack("<I", len(nf.groups))
    if nf.groups:
        out += struct.pack(f"<{len(nf.groups)}I", *nf.groups)
    for b in nf.blocks:
        out += b
    out += nf.footer
    return bytes(out)


def voxel_downsample_surface(verts: np.ndarray, normals: np.ndarray, voxel_size: float = 0.18) -> Tuple[np.ndarray, np.ndarray]:
    """Deduplicate dense high-poly head meshes onto a fine spatial grid (<0.1u error, 5-6x faster collision)."""
    if len(verts) <= 2500:
        return verts, normals
    keys = np.floor(verts / voxel_size).astype(np.int32)
    # Pack 3 signed 21-bit voxel coords into one int64 key
    packed = (
        ((keys[:, 0].astype(np.int64) + (1 << 20)) << 42)
        | ((keys[:, 1].astype(np.int64) + (1 << 20)) << 21)
        | (keys[:, 2].astype(np.int64) + (1 << 20))
    )
    _, inv, counts = np.unique(packed, return_inverse=True, return_counts=True)
    n_out = len(counts)
    v_sum = np.zeros((n_out, 3), dtype=np.float32)
    n_sum = np.zeros((n_out, 3), dtype=np.float32)
    np.add.at(v_sum, inv, verts)
    np.add.at(n_sum, inv, normals)
    v_out = v_sum / counts[:, None].astype(np.float32)
    n_len = np.maximum(np.linalg.norm(n_sum, axis=1, keepdims=True), 1e-6)
    n_out_arr = n_sum / n_len
    return v_out, n_out_arr


def compute_head_bone_weights(nf: NifFile, ts: dict, v_hs: np.ndarray, include_neck: bool = False) -> np.ndarray:
    """
    Returns per-vertex weight [0..1] indicating how strongly each vertex belongs to the head
    (vs. chest/shoulders/breast/collarbone drapes), combined with a torso Z-floor safety taper.
    When include_neck=True (used for collision resolution on hoods/collars), Neck bones are
    included down to Z=-8.0 while Chest/Collarbone armor gorgets (e.g. Mechanist Helmet neck
    ring) stay pinned to the universal vanilla neck seam instead of distorting downward.
    """
    z_floor = smoothstep(-8.5, -5.0, v_hs[:, 2]) if include_neck else smoothstep(-8.5, -4.0, v_hs[:, 2])
    if ts["skin"] >= 0:
        sk = parse_skin_instance(nf, ts["skin"])
        bnames = sk["bone_names"]
        if include_neck:
            bone_mask = np.array([("head" in bn.lower() or "neck" in bn.lower()) for bn in bnames], dtype=bool)
        else:
            bone_mask = np.array([("head" in bn.lower()) for bn in bnames], dtype=bool)
        if np.any(bone_mask) and len(ts["weights"]) == len(v_hs):
            w = np.asarray(ts["weights"], dtype=np.float32)
            bidx = np.asarray(ts["bone_indices"], dtype=np.int32)
            hw = np.clip(np.sum(w * bone_mask[np.clip(bidx, 0, len(bnames) - 1)], axis=1), 0.0, 1.0)
            if include_neck:
                # Only guarantee jaw/upper-neck clearance above Z=-4.2; leave lower chest/collarbone
                # armor gorgets (Z < -5.5) governed strictly by their Head+Neck bone weights!
                hw = np.maximum(hw, smoothstep(-5.5, -3.5, v_hs[:, 2]))
            return hw * z_floor
    return z_floor


# Canonical FO4 HEAD/Head_skin inverse-bind rotation in standard Head-Relative space
_STD_HEAD_BONE_ROT = np.array([
    [0.0,  0.0649817,  0.9978864],
    [0.0,  0.9978864, -0.0649817],
    [-1.0, 0.0,        0.0],
], dtype=np.float32)


def detect_shape_headspace_xform(nf: NifFile, ts: dict, v: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """
    Returns (M [3,3], offset [3]) mapping shape vertices into canonical FO4 Head-Relative space:
        v_hs = v @ M.T + offset
    and exact inverse back to native NIF vertex space:
        v_native = (v_hs - offset) @ M  (when M is orthonormal / scaled orthonormal).
    Handles standard head-space NIFs, world-space Z~120.84 NIFs, AND weirdly rotated
    exports like Armor_TinkerHeadgear (Y-up Z=-121 exported sideways)!
    """
    I3 = np.eye(3, dtype=np.float32)
    z0 = np.zeros(3, dtype=np.float32)
    if ts["skin"] >= 0:
        sk = parse_skin_instance(nf, ts["skin"])
        bd = parse_bone_data(nf, sk["bone_data_idx"])
        for bn in ("HEAD", "Head_skin"):
            if bn in sk["bone_names"]:
                bi = sk["bone_names"].index(bn)
                R = np.array(bd[bi]["rot"], dtype=np.float32).reshape(3, 3)
                t = np.array(bd[bi]["trans"], dtype=np.float32)
                sc = float(bd[bi]["scale"])
                if abs(sc) < 1e-6:
                    sc = 1.0
                # Check if bone rotation is significantly rotated from canonical (e.g. Tinker Headgear Y-up)
                M_rel = (_STD_HEAD_BONE_ROT.T @ R) * sc
                if float(np.linalg.norm(M_rel - I3)) > 0.25:
                    off = _STD_HEAD_BONE_ROT.T @ t
                    return M_rel.astype(np.float32), off.astype(np.float32)
                wpos = -R.T @ t / sc
                if wpos[2] > 60.0:
                    return I3, np.array([0.0, 0.0, -float(wpos[2])], dtype=np.float32)
                return I3, z0
    if len(v) > 0 and float(np.percentile(v[:, 2], 50)) > 60.0:
        return I3, np.array([0.0, 0.0, -VANILLA_HEAD_Z_WORLD], dtype=np.float32)
    return I3, z0


def detect_shape_z_offset(nf: NifFile, ts: dict, v: np.ndarray) -> float:
    _M, off = detect_shape_headspace_xform(nf, ts, v)
    return float(-off[2]) if abs(off[2]) > 1.0 else 0.0


def classify_headgear(bod2: int, verts_hs: np.ndarray, edid: str = "") -> str:
    """Auto-classify headgear into 'eyewear', 'mask', 'full_helmet', or 'hat'."""
    el = edid.lower()
    covers_crown = bool(np.any(verts_hs[:, 2] > 7.5))
    covers_lower_face = bool(np.any((verts_hs[:, 1] > 6.5) & (verts_hs[:, 2] < 2.2) & (np.abs(verts_hs[:, 0]) < 4.5)))

    # Pure eyewear (glasses, goggles, shades — does NOT cover crown or mouth)
    if (bod2 & SLOT_EYES) and not (bod2 & (SLOT_HEADTOP | SLOT_MOUTH)) and not covers_crown:
        return "eyewear"
    if any(k in el for k in ("glasses", "goggle", "shades", "eyewear", "visor")) and not (bod2 & (SLOT_HEADTOP | SLOT_MOUTH)) and not covers_crown:
        return "eyewear"

    # Full-head hoods, gas masks, enclosed helmets (covers BOTH crown AND lower face / mouth slot)
    if covers_crown and (covers_lower_face or ((bod2 & SLOT_MOUTH) != 0)):
        return "full_helmet"

    # Lower-face masks / bandanas / respirators (no crown coverage)
    if (bod2 & (SLOT_MOUTH | SLOT_BEARD)) and not covers_crown:
        return "mask"
    if any(k in el for k in ("bandana", "mask", "respirator", "surgical", "muzzle")) and not covers_crown:
        return "mask"
    if covers_lower_face and not covers_crown:
        return "mask"

    return "hat"


def _strip_small_head_islands(verts: np.ndarray, tris: np.ndarray, min_island_verts: int = 100) -> np.ndarray:
    """
    Identify tiny disconnected geometry islands inside head NIFs (whiskers, eyelashes,
    floating fur cards — e.g. 20-45 islands on FFO/K9/SNP heads) using spatially-welded
    connectivity so UV seams never split true skin. Returns boolean keep-mask.
    Only filters when large components retain >= 60% of vertices (preserves plate-armored
    heads like ProtoArgonian).
    """
    n_v = len(verts)
    if n_v < 200 or len(tris) == 0:
        return np.ones(n_v, dtype=bool)
    q = np.round(verts * 50.0).astype(np.int32)
    packed = (
        ((q[:, 0].astype(np.int64) + (1 << 20)) << 42)
        | ((q[:, 1].astype(np.int64) + (1 << 20)) << 21)
        | (q[:, 2].astype(np.int64) + (1 << 20))
    )
    _, inv = np.unique(packed, return_inverse=True)
    n_w = int(inv.max()) + 1
    parent = np.arange(n_w, dtype=np.int32)

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    wt = inv[tris]
    for a, b, c in wt:
        ra, rb, rc = find(int(a)), find(int(b)), find(int(c))
        m = ra if ra < rb else rb
        if rc < m:
            m = rc
        parent[ra] = parent[rb] = parent[rc] = m

    roots = np.array([find(i) for i in range(n_w)], dtype=np.int32)
    v_root = roots[inv]
    uniq, cnts = np.unique(v_root, return_counts=True)
    keep_roots = uniq[cnts >= min_island_verts]
    keep = np.isin(v_root, keep_roots)
    if float(np.mean(keep)) < 0.60:
        return np.ones(n_v, dtype=bool)
    return keep


class AgnosticHeadgearRefitter:
    """Geometry-aware refitter initialized purely from a race's Head.nif + optional Eyes.nif."""

    def __init__(self, head_nif_bytes: bytes, eyes_nif_bytes: Optional[bytes] = None, tweaks: Optional[dict] = None):
        head_v, head_n, head_t = extract_nif_vertices_headspace(head_nif_bytes)
        eyes_v = None
        if eyes_nif_bytes:
            eyes_v, _, _ = extract_nif_vertices_headspace(eyes_nif_bytes)

        # Strip floating whiskers / eyelashes / fur cards BEFORE anatomy segmentation & collision
        # so whiskers never inflate cheek_half_w, snout_tip_y, or blow out hoods/masks!
        main_mask = _strip_small_head_islands(head_v, head_t, min_island_verts=100)
        clean_v = head_v[main_mask]
        clean_n = head_n[main_mask]

        self.seg = segment_head_anatomy(clean_v, eyes_v)
        self.head_v = clean_v
        self.head_n = clean_n
        self.eye_x = 0.5 * (abs(self.seg["eye_l"][0]) + abs(self.seg["eye_r"][0]))
        self.eye_y = 0.5 * (self.seg["eye_l"][1] + self.seg["eye_r"][1])
        self.eye_z = 0.5 * (self.seg["eye_l"][2] + self.seg["eye_r"][2])
        # Anchor cranium pivot dynamically to this race's actual head height & depth
        # (handles both lower-set heads like Bear eye_z=2.75 and high-set heads like FFO/K9 eye_z=5.0..5.8)
        pivot_y = float(np.clip(0.5 * (self.seg["back_y"] + self.eye_y), -1.0, 1.5))
        pivot_z = float(np.clip(self.eye_z - 0.35, 1.8, 6.2))
        self.head_pivot = np.array([0.0, pivot_y, pivot_z], dtype=np.float32)

        is_ear = self.seg["is_ear"]
        outer_v, outer_n = self._filter_outer_skull_surface(clean_v[~is_ear], clean_n[~is_ear])
        self.skull_v, self.skull_n = voxel_downsample_surface(outer_v, outer_n, voxel_size=0.18)
        self.ear_v, self.ear_n = voxel_downsample_surface(clean_v[is_ear], clean_n[is_ear], voxel_size=0.18)

        tw = tweaks or {}
        self.offset_x = float(tw.get("offset_x", 0.0))
        self.offset_y = float(tw.get("offset_y", 0.0))
        self.offset_z = float(tw.get("offset_z", 0.0))
        self.scale_mult = float(tw.get("scale_mult", 1.0))
        self.snout_mult = float(tw.get("snout_mult", 1.0))
        self.clearance_add = float(tw.get("clearance_add", 0.0))

    def _filter_outer_skull_surface(self, sv: np.ndarray, sn: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """
        Strip interior head cavities (mouth palate/floor/lips/throat, hollow eye-socket roofs,
        nostril tunnels) whose inward-pointing or occluded normals trick collision into thinking
        a mask vertex sitting INSIDE the snout is 'safely outside' or shove hood brow rims DOWN
        through eye sockets.
        """
        if len(sv) < 64:
            return sv, sn
        snout_y = float(self.seg["snout_tip_y"])
        snout_z = float(self.seg["snout_tip_z"])
        piv_y = float(self.head_pivot[1])
        piv_z = float(self.head_pivot[2])

        # Medial spine running cleanly through neck -> cranium -> snout interior
        t_snout = np.clip((sv[:, 1] - (self.eye_y - 1.5)) / max(snout_y - (self.eye_y - 1.5), 2.0), 0.0, 1.0)
        cx = np.zeros(len(sv), dtype=np.float32)
        cy = (1.0 - t_snout) * piv_y + t_snout * np.minimum(sv[:, 1] - 1.2, snout_y - 1.8)
        cz = (1.0 - t_snout) * np.clip(sv[:, 2], -6.5, piv_z) + t_snout * (snout_z + 0.1)
        med = np.stack([cx, cy, cz], axis=1)
        d_med = sv - med
        d_med_n = d_med / np.maximum(np.linalg.norm(d_med, axis=1, keepdims=True), 1e-6)
        outward_med = np.sum(sn * d_med_n, axis=1)

        # Spherical ray-envelope around head_pivot so interior surfaces (e.g. mouth roof/palate
        # whose -Z normal happens to align mildly outward) are rejected when outer skin sits beyond them.
        rel = sv - self.head_pivot[None, :]
        r = np.linalg.norm(rel, axis=1)
        az = np.arctan2(rel[:, 0], rel[:, 1])
        el = np.arcsin(np.clip(rel[:, 2] / np.maximum(r, 1e-6), -1.0, 1.0))
        n_az, n_el = 120, 60
        ia = np.clip(((az + np.pi) / (2.0 * np.pi) * n_az).astype(np.int32), 0, n_az - 1)
        ie = np.clip(((el + 0.5 * np.pi) / np.pi * n_el).astype(np.int32), 0, n_el - 1)
        bins = ia * n_el + ie
        valid_env = outward_med > 0.08
        r_max = np.zeros(n_az * n_el, dtype=np.float32)
        if np.any(valid_env):
            np.maximum.at(r_max, bins[valid_env], r[valid_env])
        near_outer = r >= (r_max[bins] - 0.45)

        keep = (outward_med > 0.18) & near_outer
        if int(np.sum(keep)) < max(64, int(0.25 * len(sv))):
            return sv, sn
        return sv[keep], sn[keep]

    def _resolve_collision(
        self,
        pts: np.ndarray,
        tris: np.ndarray,
        ref_v: np.ndarray,
        ref_n: np.ndarray,
        clearance: float,
        iters: int = 3,
        smooth_iters: int = 3,
        weight_mask: Optional[np.ndarray] = None,
    ) -> Tuple[np.ndarray, float, float]:
        if len(pts) == 0 or len(ref_v) == 0:
            return pts, 99.0, 0.0
        pmin = pts.min(axis=0) - 6.5
        pmax = pts.max(axis=0) + 6.5
        in_box = np.all((ref_v >= pmin) & (ref_v <= pmax), axis=1)
        if not np.any(in_box):
            return pts, 99.0, 0.0
        sub_v = ref_v[in_box]
        sub_n = ref_n[in_box]
        u, v_adj, deg = build_vertex_adjacency(len(pts), tris)
        cur = pts.copy()
        wmask = np.ones(len(pts), dtype=np.float32) if weight_mask is None else np.clip(weight_mask, 0.0, 1.0)

        # Medial head+neck spine reference: above Z=-1.5 uses cranium head_pivot; below Z=-1.5
        # transitions smoothly to the vertical neck centerline (0, -0.8, z) so radial tests and
        # push directions at the neck are HORIZONTAL (expanding collars cleanly around the neck
        # instead of crushing them -3u straight down into an accordion!).
        def spine_center(p: np.ndarray) -> np.ndarray:
            t_neck = smoothstep(-1.0, -5.0, p[:, 2])
            sx = np.zeros(len(p), dtype=np.float32)
            sy = (1.0 - t_neck) * float(self.head_pivot[1]) + t_neck * (-0.8)
            sz = (1.0 - t_neck) * float(self.head_pivot[2]) + t_neck * p[:, 2]
            return np.stack([sx, sy, sz], axis=1)

        # Identify inward-facing inner-lining vertices AND deep interior occlusion baffles:
        #  - Inside cranium: spherical r0 < 4.8 catches brain baffles (BoS Hood Y=+0.5 cap)
        #  - Inside central throat/spine core (all Z below head_pivot): hypot(x, y) < 2.6 closes
        #    any vertical gap on high-eyed races (e.g. FFO/K9 head_pivot.z=+4.6..+5.5) where lifted
        #    throat-plug vertices otherwise slip between r_sph0 < 4.8 and Z < -1.8!
        #  - Inside lower neck (Z < -1.8): cylindrical radius < 3.8 around (0, -0.8) catches wider
        #    neck-cap plugs (BoS Hood, Marine UnderArmor, SentryBot, Mechanist Helmet bottom seal)
        is_inner = np.zeros(len(pts), dtype=bool)
        sc0 = spine_center(pts)
        rad_vec0 = pts - sc0
        r_spine0 = np.linalg.norm(rad_vec0, axis=1)
        r_sph0 = np.linalg.norm(pts - self.head_pivot[None, :], axis=1)
        r_throat_xy0 = np.hypot(pts[:, 0], pts[:, 1])
        r_neck_xy0 = np.hypot(pts[:, 0], pts[:, 1] + 0.8)
        is_deep_baffle = (
            (r_sph0 < 4.8)
            | ((pts[:, 2] < float(self.head_pivot[2])) & (r_throat_xy0 < 2.6))
            | ((pts[:, 2] < -1.8) & (r_neck_xy0 < 3.8))
        )
        if len(tris) > 0:
            fn = np.cross(pts[tris[:, 1]] - pts[tris[:, 0]], pts[tris[:, 2]] - pts[tris[:, 0]])
            vn = np.zeros_like(pts)
            for k_c in range(3):
                np.add.at(vn, tris[:, k_c], fn)
            vn /= np.maximum(np.linalg.norm(vn, axis=1, keepdims=True), 1e-6)
            rad0 = rad_vec0 / np.maximum(r_spine0[:, None], 1e-6)
            cand_inner = (np.sum(vn * rad0, axis=1) < -0.25) | is_deep_baffle
            # Only treat as interior lining when an actual outer shell exists (>= 35% outer verts)
            if np.mean(~cand_inner) >= 0.35:
                is_inner = cand_inner
        else:
            if np.mean(~is_deep_baffle) >= 0.35:
                is_inner = is_deep_baffle
        outer_w = np.where(is_inner, 0.0, wmask).astype(np.float32)

        for _ in range(iters):
            idx, d2 = chunked_nearest(cur, sub_v)
            nearest = sub_v[idx]
            nrm = sub_n[idx]
            delta = cur - nearest
            sdist = np.sum(delta * nrm, axis=1)
            dist = np.sqrt(d2)
            # Radial guard relative to the medial head+neck spine: a headgear vertex sitting
            # farther from the spine than the nearest skull/neck point is OUTSIDE, never penetrating!
            sc_cur = spine_center(cur)
            sc_near = spine_center(nearest)
            cur_r = np.linalg.norm(cur - sc_cur, axis=1)
            near_r = np.linalg.norm(nearest - sc_near, axis=1)
            radially_inside = cur_r < (near_r + clearance)
            close = (dist < 5.0) & (outer_w > 0.05) & radially_inside
            pen = close & (sdist < clearance)
            push_mag = np.where(pen, np.clip(clearance - sdist, 0.0, 6.0), 0.0) * outer_w

            # Also check triangle centroids gently on normal exterior face/skull triangles so large
            # low-poly triangles don't slice through curved skulls/chins — excluding giant flat
            # underside/neck sealing caps (max_edge >= 5.5, Z <= -4.0, or downward-facing caps)
            # so rigid gorgets like Mechanist Helmet never spike downward!
            if len(tris) > 0:
                v0_t = cur[tris[:, 0]]
                v1_t = cur[tris[:, 1]]
                v2_t = cur[tris[:, 2]]
                tri_c = (v0_t + v1_t + v2_t) * (1.0 / 3.0)
                e01 = np.linalg.norm(v1_t - v0_t, axis=1)
                e12 = np.linalg.norm(v2_t - v1_t, axis=1)
                e20 = np.linalg.norm(v0_t - v2_t, axis=1)
                max_edge = np.maximum(np.maximum(e01, e12), e20)
                tfn = np.cross(v1_t - v0_t, v2_t - v0_t)
                tfn /= np.maximum(np.linalg.norm(tfn, axis=1, keepdims=True), 1e-6)
                t_sc = spine_center(tri_c)
                t_rad = tri_c - t_sc
                t_rad_n = t_rad / np.maximum(np.linalg.norm(t_rad, axis=1, keepdims=True), 1e-6)
                tri_valid = (
                    ~(is_inner[tris[:, 0]] | is_inner[tris[:, 1]] | is_inner[tris[:, 2]])
                    & (tri_c[:, 2] > -4.0)
                    & (max_edge < 5.5)
                    & (np.sum(tfn * t_rad_n, axis=1) > -0.05)
                )
                if np.any(tri_valid):
                    c_idx, c_d2 = chunked_nearest(tri_c, sub_v)
                    c_near = sub_v[c_idx]
                    c_sd = np.sum((tri_c - c_near) * sub_n[c_idx], axis=1)
                    c_r = np.linalg.norm(tri_c - t_sc, axis=1)
                    c_nr = np.linalg.norm(c_near - spine_center(c_near), axis=1)
                    c_pen = tri_valid & (c_r < c_nr + clearance * 0.75) & (np.sqrt(c_d2) < 4.0) & (c_sd < clearance * 0.75)
                    if np.any(c_pen):
                        c_push = np.where(c_pen, np.clip(clearance * 0.75 - c_sd, 0.0, 1.8), 0.0)
                        v_c_push = np.zeros(len(cur), dtype=np.float32)
                        for col_k in range(3):
                            np.maximum.at(v_c_push, tris[:, col_k], c_push)
                        v_c_push *= outer_w
                        push_mag = np.maximum(push_mag, v_c_push)
                        pen = pen | (v_c_push > 0.02)

            if not np.any(pen):
                break
            rad = cur - sc_cur
            rad_n = rad / np.maximum(np.linalg.norm(rad, axis=1, keepdims=True), 1e-6)
            # Guarantee push direction always has a strictly outward component from the medial spine
            n_out = np.where((np.sum(nrm * rad_n, axis=1) > 0.0)[:, None], nrm, rad_n)
            push_dir = 0.60 * n_out + 0.40 * rad_n
            push_dir /= np.maximum(np.linalg.norm(push_dir, axis=1, keepdims=True), 1e-6)
            disp = push_dir * push_mag[:, None]
            # Never telescope/crush neck collars vertically downward below Z=-2.5: damp vertical
            # collision displacement smoothly into pure horizontal radial expansion around the neck!
            neck_z_damp = smoothstep(-6.0, -2.0, cur[:, 2])
            disp[:, 2] *= neck_z_damp
            if smooth_iters > 0 and len(u) > 0:
                disp = smooth_field(disp, u, v_adj, deg, iters=smooth_iters, alpha=0.45)
                disp[pen] = np.maximum(np.linalg.norm(disp[pen], axis=1, keepdims=True), push_mag[pen, None] * 0.90) * push_dir[pen]
                disp[:, 2] *= neck_z_damp
                disp *= outer_w[:, None]
            cur = cur + disp

        # Carry inner-lining vertices smoothly along with their nearest outer-shell displacement
        # so double-sided hoods/masks expand cohesively without inner linings bursting through!
        # Deep interior occlusion baffles (r0 < 4.8, e.g. BoS Hood's Y=+0.5 center cap) stay frozen.
        if np.any(is_inner) and np.any(~is_inner):
            outer_idx = np.where(~is_inner)[0]
            inner_idx = np.where(is_inner)[0]
            outer_disp = cur[outer_idx] - pts[outer_idx]
            nidx, nd2 = chunked_nearest(pts[inner_idx], pts[outer_idx])
            ndist = np.sqrt(nd2)
            carry_w = np.where(is_deep_baffle[inner_idx], 0.0, (1.0 - smoothstep(0.6, 2.2, ndist)) * wmask[inner_idx])
            cur[inner_idx] = pts[inner_idx] + outer_disp[nidx] * carry_w[:, None]

        idx_f, d2_f = chunked_nearest(cur, sub_v)
        sdist_f = np.sum((cur - sub_v[idx_f]) * sub_n[idx_f], axis=1)
        cur_rf = np.linalg.norm(cur - spine_center(cur), axis=1)
        near_rf = np.linalg.norm(sub_v[idx_f] - spine_center(sub_v[idx_f]), axis=1)
        close_f = (~is_inner) & (np.sqrt(d2_f) < 3.5) & (wmask > 0.25)
        if np.any(close_f):
            pen_f = (sdist_f < 0.0) & (cur_rf < near_rf)
            pen_close = close_f & pen_f
            min_clear = float(np.min(sdist_f[pen_close])) if np.any(pen_close) else float(np.min(sdist_f[close_f]))
            pct_pen = float(100.0 * np.sum(pen_close) / max(int(np.sum(close_f)), 1))
        else:
            min_clear, pct_pen = 5.0, 0.0
        return cur, min_clear, pct_pen

    def _warp_eyewear(self, v: np.ndarray, head_w: np.ndarray, combined_lens_cz: Optional[float] = None) -> np.ndarray:
        out = v.copy()
        sx = np.clip(self.eye_x / VANILLA_EYE_X, 0.85, 1.35)
        dy = self.eye_y - VANILLA_EYE_Y
        # Center the actual front lenses vertically on the race's eye_z (using combined_lens_cz
        # across all shapes so glass lenses and frames receive the exact same vertical shift).
        if combined_lens_cz is not None:
            lens_cz = combined_lens_cz
        else:
            front_lens = (out[:, 1] > np.percentile(out[:, 1], 55)) & (np.abs(out[:, 0]) > 0.8) & (np.abs(out[:, 0]) < 5.5)
            lens_cz = float(np.median(out[front_lens, 2])) if np.any(front_lens) else VANILLA_EYE_Z
        dz = self.eye_z - lens_cz
        out[:, 0] *= sx
        out[:, 1] += dy
        out[:, 2] += dz

        snout_extra = max(0.0, self.seg["snout_tip_y"] - VANILLA_NOSE_TIP_Y)
        if snout_extra > 0.5:
            out[:, 1] += min(0.85, 0.14 * snout_extra)

        cheek_extra = max(0.0, self.seg["cheek_half_w"] - 6.4)
        if cheek_extra > 0.2:
            arm_w = smoothstep(self.eye_y - 0.5, self.eye_y - 4.5, out[:, 1]) * smoothstep(2.5, 5.5, np.abs(out[:, 0]))
            out[:, 0] += np.sign(out[:, 0]) * arm_w * min(cheek_extra * 0.65, 2.2)

        # Pull any rear goggle strap (y < -1.0) forward smoothly so it hugs this race's
        # actual cranium back_y instead of floating behind shallower anthro skulls.
        rear_mask = out[:, 1] < -1.0
        if np.any(rear_mask):
            strap_back_y = float(np.percentile(out[rear_mask, 1], 5))
            target_back_y = float(self.seg["back_y"]) - 0.35
            if strap_back_y < target_back_y:
                pull_w = smoothstep(-0.5, -5.5, out[:, 1])
                out[:, 1] += pull_w * (target_back_y - strap_back_y)
        return out

    def _warp_mask(self, v: np.ndarray, head_w: np.ndarray) -> np.ndarray:
        out = v.copy()
        dz_eye = self.eye_z - VANILLA_EYE_Z
        z_scale = 0.85 if dz_eye > 0.0 else 0.65
        out[:, 2] += head_w * (dz_eye * z_scale)

        # Strictly measure the FRONT of the mask (Y > 2.0) so rear tie knots never fool mask_front_y!
        front_band = (
            (out[:, 1] > 2.0)
            & (out[:, 2] >= self.eye_z - 7.0)
            & (out[:, 2] <= self.eye_z + 2.5)
            & (np.abs(out[:, 0]) < 4.5)
        )
        mask_front_y = max(7.5, float(np.percentile(out[front_band, 1], 95))) if np.any(front_band) else VANILLA_NOSE_TIP_Y
        needed_push = min(7.0, max(0.0, (self.seg["snout_tip_y"] + 0.65) - mask_front_y) * self.snout_mult)
        if needed_push > 0.05:
            front_w = smoothstep(self.eye_y - 2.5, self.eye_y + 2.0, out[:, 1])
            snout_bot = min(self.eye_z - 4.8, float(self.seg["snout_tip_z"]) - 2.2)
            z_w = smoothstep(snout_bot - 3.5, snout_bot, out[:, 2]) * (1.0 - smoothstep(self.eye_z + 1.2, self.eye_z + 3.8, out[:, 2]))
            center_w = 1.0 - smoothstep(2.8, 6.5, np.abs(out[:, 0]))
            mask_w = head_w * front_w * z_w * (0.35 + 0.65 * center_w)
            out[:, 1] += mask_w * needed_push

            snout_tip_dz = self.seg["snout_tip_z"] - (self.eye_z - 1.8)
            out[:, 2] += mask_w * center_w * np.clip(snout_tip_dz * 0.35, -1.8, 1.5)
        return out

    def _warp_hat(self, v: np.ndarray, head_w: np.ndarray, full_helmet: bool, combined_front_y: Optional[float] = None) -> np.ndarray:
        out = v.copy()

        # Step 1: Eye-level vertical lift for higher-set anthro heads (e.g. FFO / K9 / SNP where
        # eyes sit +1.5..+2.5u higher on the neck than vanilla human 3.25!). Never drop brims
        # downward onto eyebrows on lower-eyed heads (dz_base >= 0.0).
        dz_eye = self.eye_z - VANILLA_EYE_Z
        dz_base = float(np.clip(dz_eye, 0.0, 2.8))
        if dz_base > 0.02:
            # Lift the entire head-attached hat/hood/helmet cleanly while anchoring shoulder/collar drapes
            lift_w = head_w * smoothstep(-6.5, -2.5, out[:, 2])
            out[:, 2] += lift_w * dz_base

        # Step 2: Settle or raise ONLY the upper crown dome relative to the eye-aligned vanilla crown!
        dz_crown_rem = self.seg["crown_z"] - (VANILLA_CROWN_Z + dz_base)
        if dz_crown_rem < 0.0:
            # Never squash hood brow rims or hat brims downward onto the eyes; settle only the upper dome.
            crown_w = head_w * smoothstep(self.eye_z + 1.8, self.eye_z + 5.8, out[:, 2])
            max_settle = -1.15 if dz_base > 0.5 else -0.65
            out[:, 2] += crown_w * max(dz_crown_rem, max_settle)
        else:
            crown_w = head_w * smoothstep(self.eye_z + 0.5, self.eye_z + 4.5, out[:, 2])
            out[:, 2] += crown_w * min(dz_crown_rem, 2.5)

        cheek_ratio = np.clip(self.seg["cheek_half_w"] / 6.8, 0.95, 1.25)
        if cheek_ratio > 1.01:
            side_w = head_w * smoothstep(3.0, 6.5, np.abs(out[:, 0]))
            out[:, 0] *= 1.0 + (cheek_ratio - 1.0) * 0.55 * side_w

        if full_helmet:
            # Measure how far forward this helmet's own snout/mouth faceplate already extends
            # (strictly below eye_z so overhanging hood brims/visors don't mask a tight mouth wrap,
            # and using combined_front_y across multi-shape helmets like SpaceSuit so outer glass
            # bubbles aren't misread as recessed!).
            if combined_front_y is not None:
                helmet_front_y = combined_front_y
            else:
                front_band = (head_w > 0.5) & (out[:, 2] >= self.eye_z - 5.0) & (out[:, 2] <= self.eye_z - 0.2) & (np.abs(out[:, 0]) < 3.5)
                helmet_front_y = float(np.percentile(out[front_band, 1], 90)) if np.any(front_band) else VANILLA_NOSE_TIP_Y
            needed_push = max(0.0, (self.seg["snout_tip_y"] + 0.70) - helmet_front_y) * self.snout_mult
            # Allow long-snouted races (Horse/Deer/Wolf/GShep ~15u) to push tight fabric/metal faceplates
            # cleanly past the nose, while capping already-deep domes (SpaceSuit >= 11.8) against coning.
            push_cap = 6.5 if helmet_front_y < 11.5 else 3.5
            needed_push = min(needed_push, push_cap)
            if needed_push > 0.05:
                y_w = smoothstep(self.eye_y - 1.2, self.eye_y + 2.6, out[:, 1])
                # Cover both snout tip AND lower jaw/chin (including long downward-sloping
                # snouts like Horse & Deer!) while stopping sharply at eye level so overhanging
                # hood brims keep natural vanilla length!
                snout_bot = min(self.eye_z - 4.8, float(self.seg["snout_tip_z"]) - 2.2)
                z_w = (
                    smoothstep(snout_bot - 3.6, snout_bot, out[:, 2])
                    * (1.0 - smoothstep(self.eye_z - 0.8, self.eye_z + 0.8, out[:, 2]))
                )
                snout_hw = max(2.2, float(self.seg.get("snout_half_width", 2.4)))
                cheek_hw = max(snout_hw + 2.6, float(self.seg.get("cheek_half_w", 6.2)) * 0.88)
                x_w = 1.0 - smoothstep(snout_hw, cheek_hw, np.abs(out[:, 0]))
                face_w = head_w * y_w * z_w * x_w
                out[:, 1] += face_w * needed_push
                snout_tip_dz = self.seg["snout_tip_z"] - (self.eye_z - 1.5)
                out[:, 2] += face_w * np.clip(snout_tip_dz * 0.35, -2.2, 1.5)
        return out

    def _apply_user_tweaks(self, v: np.ndarray, head_w: np.ndarray, cat: str) -> np.ndarray:
        if (
            abs(self.offset_x) < 1e-5
            and abs(self.offset_y) < 1e-5
            and abs(self.offset_z) < 1e-5
            and abs(self.scale_mult - 1.0) < 1e-5
        ):
            return v
        out = v.copy()
        w = np.ones((len(out), 1), dtype=np.float32) if cat == "eyewear" else head_w[:, None]
        if abs(self.scale_mult - 1.0) >= 1e-5:
            out = out + w * ((out - self.head_pivot[None, :]) * (self.scale_mult - 1.0))
        shift = np.array([self.offset_x, self.offset_y, self.offset_z], dtype=np.float32)
        out = out + w * shift[None, :]
        return out

    def _collide_shape(self, warped: np.ndarray, tris: np.ndarray, head_w: np.ndarray, cat: str) -> Tuple[np.ndarray, float, float]:
        c_add = self.clearance_add
        if cat == "eyewear":
            return self._resolve_collision(warped, tris, self.skull_v, self.skull_n, clearance=max(0.05, 0.35 + c_add), iters=3, smooth_iters=3, weight_mask=None)
        if cat == "mask":
            return self._resolve_collision(warped, tris, self.skull_v, self.skull_n, clearance=max(0.05, 0.45 + c_add), iters=4, smooth_iters=4, weight_mask=head_w)

        # Fit hats, hoods, and helmets strictly to skull/snout/cheeks — never bulge or distort
        # crowns for ears (anthro ears poke naturally through headwear).
        # Use smooth_iters=7 so tight open-face balaclavas/hoods (like BoS Hood) drape smoothly
        # across wide brow ridges without pinching at the corners.
        return self._resolve_collision(warped, tris, self.skull_v, self.skull_n, clearance=max(0.05, 0.45 + c_add), iters=3, smooth_iters=7, weight_mask=head_w)

    def refit_nif_bytes(self, nif_bytes: bytes, bod2: int, edid: str = "", allowed_categories: Optional[set] = None) -> Tuple[bytes, dict]:
        nf = NifFile(nif_bytes)
        all_hs = []
        shapes = []
        for i in range(nf.num_blocks):
            if nf.block_type(i) in ("BSTriShape", "BSSubIndexTriShape"):
                ts = parse_trishape(nf, i)
                if ts["num_verts"] == 0:
                    continue
                v = np.asarray(ts["verts"], dtype=np.float32)
                M_xform, off_xform = detect_shape_headspace_xform(nf, ts, v)
                v_hs = (v @ M_xform.T) + off_xform[None, :]
                head_w = compute_head_bone_weights(nf, ts, v_hs, include_neck=False)
                collide_w = compute_head_bone_weights(nf, ts, v_hs, include_neck=True)
                all_hs.append(v_hs)
                shapes.append((i, ts, (M_xform, off_xform), v_hs, head_w, collide_w))

        if not shapes:
            return nif_bytes, {"category": "empty", "min_clearance": 99.0, "pct_penetrating": 0.0}

        cat = classify_headgear(bod2, np.vstack(all_hs), edid=edid)
        if allowed_categories and cat not in allowed_categories:
            return nif_bytes, {"category": cat, "skipped": True, "min_clearance": 99.0, "pct_penetrating": 0.0}

        # Measure combined front-Y / lens-Z across ALL shapes so multi-shape helmets & glasses
        # move cohesively without splitting frames from glass visors/lenses.
        combined_front_y: Optional[float] = None
        combined_lens_cz: Optional[float] = None
        comb_v = np.vstack(all_hs)
        if cat == "full_helmet":
            comb_hw = np.concatenate([s[4] for s in shapes])
            # Measure unwarped vanilla helmet faceplate strictly below VANILLA_EYE_Z (not self.eye_z!)
            fb = (comb_hw > 0.5) & (comb_v[:, 2] >= VANILLA_EYE_Z - 5.0) & (comb_v[:, 2] <= VANILLA_EYE_Z - 0.2) & (np.abs(comb_v[:, 0]) < 3.5)
            if np.any(fb):
                combined_front_y = float(np.percentile(comb_v[fb, 1], 95))
        elif cat == "eyewear":
            fl = (comb_v[:, 1] > np.percentile(comb_v[:, 1], 55)) & (np.abs(comb_v[:, 0]) > 0.8) & (np.abs(comb_v[:, 0]) < 5.5)
            if np.any(fl):
                combined_lens_cz = float(np.median(comb_v[fl, 2]))

        # Step 1: Apply identical analytical warp + optional user tweaks to every shape
        warped_list: List[np.ndarray] = []
        for _idx, _ts, _zoff, v_hs, head_w, _collide_w in shapes:
            if cat == "eyewear":
                w = self._warp_eyewear(v_hs, head_w, combined_lens_cz=combined_lens_cz)
            elif cat == "mask":
                w = self._warp_mask(v_hs, head_w)
            else:
                w = self._warp_hat(v_hs, head_w, full_helmet=(cat == "full_helmet"), combined_front_y=combined_front_y)
            w = self._apply_user_tweaks(w, head_w, cat)
            warped_list.append(w)

        # Step 2: Separate primary structural shapes from small accessory shapes (lenses, headlamps)
        # so small accessories inherit their parent shape's collision push and stay welded cleanly.
        max_verts = max(len(w) for w in warped_list)
        is_accessory = [
            (len(shapes) > 1 and len(w) < 150 and len(w) < 0.30 * max_verts)
            for w in warped_list
        ]

        final_list: List[Optional[np.ndarray]] = [None] * len(shapes)
        primary_pre = []
        primary_disp = []
        worst_clear = 99.0
        worst_pen = 0.0

        for si, ((idx, ts, zoff, _v_hs, _head_w, collide_w), w) in enumerate(zip(shapes, warped_list)):
            if is_accessory[si]:
                continue
            tris = np.asarray(ts["tris"], dtype=np.int32)
            new_hs, mc, pp = self._collide_shape(w, tris, collide_w, cat)
            final_list[si] = new_hs
            primary_pre.append(w)
            primary_disp.append(new_hs - w)
            worst_clear = min(worst_clear, mc)
            worst_pen = max(worst_pen, pp)

        # Step 3: Propagate parent collision displacement to small accessory shapes (glass lenses, helmet lights)
        if primary_pre and any(is_accessory):
            ref_pre = np.vstack(primary_pre)
            ref_disp = np.vstack(primary_disp)
            for si, ((idx, ts, zoff, _v_hs, _head_w, collide_w), w) in enumerate(zip(shapes, warped_list)):
                if not is_accessory[si]:
                    continue
                nidx, nd2 = chunked_nearest(w, ref_pre)
                ndist = np.sqrt(nd2)
                weight = (1.0 - smoothstep(1.5, 4.0, ndist))[:, None]
                carried = w + ref_disp[nidx] * weight
                tris = np.asarray(ts["tris"], dtype=np.int32)
                wmask = None if cat == "eyewear" else collide_w
                new_hs, _mc, _pp = self._resolve_collision(carried, tris, self.skull_v, self.skull_n, clearance=0.20, iters=1, smooth_iters=2, weight_mask=wmask)
                final_list[si] = new_hs

        total_verts = 0
        for (idx, ts, (M_xform, off_xform), _v_hs, _head_w, _collide_w), new_hs in zip(shapes, final_list):
            assert new_hs is not None
            total_verts += len(new_hs)
            # Exact inverse mapping from canonical Head-Relative space back to native NIF space
            M_inv = np.linalg.inv(M_xform).astype(np.float32)
            new_v = (new_hs - off_xform[None, :]) @ M_inv.T
            nf.blocks[idx] = rebuild_trishape_block(ts, new_v.tolist(), update_subindex=False)

        return write_nif_bytes(nf), {
            "category": cat,
            "verts": total_verts,
            "min_clearance": round(worst_clear, 3),
            "pct_penetrating": round(worst_pen, 2),
        }


def scan_plugin_records_with_flags(esp_path: str, wanted_sigs: set) -> Tuple[List[str], Dict[bytes, Dict[int, Tuple[int, List[Tuple[bytes, bytes]]]]]]:
    """Parse master list and requested top-level records (preserving raw record header flags)."""
    raw = open(esp_path, "rb").read()
    tes4_sz = struct.unpack_from("<I", raw, 4)[0]
    tes4_subs = parse_subrecords(raw[24:24 + tes4_sz])
    masters = [v.rstrip(b"\x00").decode("latin1", errors="replace") for k, v in tes4_subs if k == b"MAST"]
    out: Dict[bytes, Dict[int, Tuple[int, List[Tuple[bytes, bytes]]]]] = {s: {} for s in wanted_sigs}

    def walk(pos: int, end: int):
        while pos + 24 <= end:
            sig = raw[pos:pos + 4]
            sz = struct.unpack_from("<I", raw, pos + 4)[0]
            if sig == b"GRUP":
                glabel = raw[pos + 8:pos + 12]
                gtype = struct.unpack_from("<I", raw, pos + 12)[0]
                if gtype != 0 or glabel in wanted_sigs:
                    walk(pos + 24, pos + sz)
                pos += sz
            else:
                if sig in wanted_sigs:
                    fl, fid = struct.unpack_from("<II", raw, pos + 8)
                    body = raw[pos + 24:pos + 24 + sz]
                    if fl & 0x00040000:
                        body = zlib.decompress(body[4:])
                    out[sig][fid] = (fl, parse_subrecords(body))
                pos += 24 + sz

    walk(24 + tes4_sz, len(raw))
    return masters, out


def owner_and_local(raw_fid: int, src_masters: List[str], src_plugin: str) -> Tuple[str, int]:
    hi = (raw_fid >> 24) & 0xFF
    lo = raw_fid & 0x00FFFFFF
    owner = src_masters[hi] if hi < len(src_masters) else src_plugin
    return owner, lo


def zstr(s: str) -> bytes:
    return s.encode("ascii", errors="replace") + b"\x00"


def pack_sub(sig: bytes, data: bytes) -> bytes:
    if len(data) > 0xFFFF:
        return b"XXXX" + struct.pack("<HI", 4, len(data)) + sig + struct.pack("<H", 0) + data
    return sig + struct.pack("<H", len(data)) + data


def pack_rec(sig: bytes, fid: int, subs: list, flags: int = 0) -> bytes:
    body = b"".join(pack_sub(k, v) for k, v in subs)
    flags &= ~0x00040000
    return struct.pack("<4sIIIHHHH", sig, len(body), flags, fid, 0, 0, FO4_INTERNAL_VER, 0) + body


def pack_grup(label: bytes, rec_blobs: list) -> bytes:
    body = b"".join(rec_blobs)
    return struct.pack("<4sI4sIII", b"GRUP", 24 + len(body), label, 0, 0, 0) + body


def slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]+", "", s.replace(" ", "_").replace("-", "_"))


def bump_dnam_priority(dnam_bytes: bytes) -> bytes:
    """Bump ARMA DNAM ucMalePriority & ucFemalePriority by +1 (clamped 1..127) so SetBipedPart picks us over HumanRace."""
    if len(dnam_bytes) < 2:
        return dnam_bytes
    b = bytearray(dnam_bytes)
    b[0] = min(127, max(1, b[0] + 1))
    b[1] = min(127, max(1, b[1] + 1))
    return bytes(b)


def write_esl_arma_shard(
    out_dir: str,
    esp_name: str,
    arma_specs: List[dict],
) -> Tuple[str, List[Tuple[str, int, int, str, int]]]:
    """
    Writes one strictly ESL-flagged (0x0200, <= 2000 ARMAs) ARMA-only plugin with minimal MAST list,
    and returns (esp_path, manifest_links) where each link is (armo_plug, armo_local, indx, esp_name, arma_local).
    """
    # Collect all required masters first, then sort into canonical FO4 load-order grouping
    # (Official Bethesda ESMs -> other .esm -> .esl -> .esp) so FO4Edit/LOOT/MO2 see zero
    # unsorted-master warnings!
    raw_masters: Dict[str, str] = {"fallout4.esm": "Fallout4.esm"}

    def collect_master(plug_name: str):
        kl = plug_name.lower()
        if kl not in raw_masters:
            raw_masters[kl] = plug_name

    for sp in arma_specs:
        for r_plug, _r_lo, _r_edid in sp["races"]:
            collect_master(r_plug)
        for k, v in sp["src_arma_subs"]:
            if k in ARMA_SINGLE_FID_TAGS and len(v) == 4:
                raw_fid = struct.unpack("<I", v)[0]
                if raw_fid != 0:
                    own, _lo = owner_and_local(raw_fid, sp["src_arma_masters"], sp["src_arma_plugin"])
                    collect_master(own)

    bethesda_rank = {nm.lower(): i for i, nm in enumerate(BETHESDA_GEAR_ESMS)}

    def master_sort_key(plug_name: str) -> Tuple[int, int, str]:
        pl = plug_name.lower()
        if pl in bethesda_rank:
            return (0, bethesda_rank[pl], pl)
        if pl.endswith(".esm"):
            return (1, 0, pl)
        if pl.endswith(".esl"):
            return (2, 0, pl)
        return (3, 0, pl)

    masters: List[str] = sorted(raw_masters.values(), key=master_sort_key)
    master_idx: Dict[str, int] = {m.lower(): i for i, m in enumerate(masters)}

    def ensure_master(plug_name: str) -> int:
        kl = plug_name.lower()
        if kl not in master_idx:
            master_idx[kl] = len(masters)
            masters.append(plug_name)
        return master_idx[kl]

    def remap(owner_plug: str, local_fid: int) -> int:
        return (ensure_master(owner_plug) << 24) | (local_fid & 0x00FFFFFF)

    next_local = 0x00000800
    arma_blobs: List[bytes] = []
    manifest_links: List[Tuple[str, int, int, str, int]] = []

    for sp in arma_specs:
        arma_local = next_local
        next_local += 1
        arma_fid = (len(masters) << 24) | arma_local

        primary_plug, primary_lo, _primary_edid = sp["races"][0]
        primary_rfid = remap(primary_plug, primary_lo)
        add_rfids = [remap(rp, rl) for rp, rl, _re in sp["races"][1:]]

        new_subs: List[Tuple[bytes, bytes]] = []
        has_dnam = False
        wrote_mod2 = False
        wrote_mod3 = False
        for k, v in sp["src_arma_subs"]:
            if k == b"EDID":
                new_subs.append((k, zstr(sp["edid"])))
            elif k == b"RNAM":
                new_subs.append((k, struct.pack("<I", primary_rfid)))
            elif k == b"DNAM":
                new_subs.append((k, bump_dnam_priority(v)))
                has_dnam = True
            elif k == b"MODL":
                continue  # Replace HumanRace additionalRaces with geometry-group sibling races below
            elif k == b"MOD2":
                new_subs.append((k, zstr(sp["rel_m"])))
                wrote_mod2 = True
            elif k == b"MOD3":
                new_subs.append((k, zstr(sp["rel_f"])))
                wrote_mod3 = True
            elif k in (b"MO2T", b"MO3T", b"MOD4", b"MO4T", b"MO4S", b"MOD5", b"MO5T", b"MO5S"):
                continue
            elif k in ARMA_SINGLE_FID_TAGS and len(v) == 4:
                raw_fid = struct.unpack("<I", v)[0]
                if raw_fid != 0:
                    own, lo = owner_and_local(raw_fid, sp["src_arma_masters"], sp["src_arma_plugin"])
                    new_subs.append((k, struct.pack("<I", remap(own, lo))))
                else:
                    new_subs.append((k, v))
            else:
                new_subs.append((k, v))

        # Guarantee both male (MOD2) and female (MOD3) refitted paths exist even when vanilla
        # unisex headgear omitted MOD3, so dimorphic races always get gender-matched fits!
        if not wrote_mod2 and sp["rel_m"]:
            new_subs.append((b"MOD2", zstr(sp["rel_m"])))
        if not wrote_mod3 and sp["rel_f"]:
            new_subs.append((b"MOD3", zstr(sp["rel_f"])))

        if not has_dnam:
            new_subs.append((b"DNAM", struct.pack("<BBHBBHf", 1, 1, 0, 0, 0, 0, 0.0)))

        # Emit sibling races sharing this exact head geometry into Additional Races (MODL)
        for arf in add_rfids:
            new_subs.append((b"MODL", struct.pack("<I", arf)))

        arma_blobs.append(pack_rec(b"ARMA", arma_fid, new_subs))

        for armo_plug, armo_local, indx in sp["linked_armos"]:
            manifest_links.append((armo_plug, armo_local, indx, esp_name, arma_local))

    # Use FO4 header version 0.95 (universal across 1.10.163 OG, 1.10.980+ NG, CK, and FO4Edit)
    tes4_subs = [
        (b"HEDR", struct.pack("<fII", 0.95, len(arma_blobs) + 1, next_local)),
        (b"CNAM", zstr("AnthroCore")),
        (b"SNAM", zstr(f"AnthroCore Zero-Conflict Headgear ARMA Refits ({len(arma_blobs)} ARMAs)")),
    ]
    for m in masters:
        tes4_subs.extend([(b"MAST", zstr(m)), (b"DATA", struct.pack("<Q", 0))])
    tes4_subs.append((b"INTV", struct.pack("<I", 1)))
    tes4 = pack_rec(b"TES4", 0, tes4_subs, flags=0x0200)  # ESL flagged!

    esp_path = os.path.join(out_dir, esp_name)
    open(esp_path, "wb").write(tes4 + pack_grup(b"ARMA", arma_blobs))
    return esp_path, manifest_links


def build_headgear_patch(
    race_esps: Sequence[str],
    gear_esps: Sequence[str],
    asset_roots: Sequence[str],
    out_dir: str,
    max_items: int = 0,
    categories: Optional[set] = None,
    patch_esp_base: str = "AnthroCore_HeadgearRefits",
    tweaks: Optional[dict] = None,
    log_cb: Optional[Callable[[str], None]] = None,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_event=None,
) -> dict:
    """
    End-to-end race-agnostic headgear refit builder:
      1) Auto-discovers all playable adult custom races from race_esps (zero JSON!)
      2) Groups races sharing identical (Head.nif, Eyes.nif) geometry so zero duplicate NIFs/ARMAs are created
      3) Scans playable headgear ARMOs + multi-ARMA links across all gear_esps (cross-master safe)
      4) Refits female/male headgear NIFs per geometry group (deduplicated per source NIF + category)
      5) Emits zero-conflict ESL ARMA-only plugin(s) + F4SE runtime linker manifest
    """
    def emit(msg: str):
        if log_cb is not None:
            log_cb(msg + "\n")
        else:
            print(msg, flush=True)

    def check_cancel():
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Build cancelled by user.")

    t_start = time.perf_counter()
    emit(f"Indexing loose folders & BA2 archives across {len(asset_roots)} asset root(s)...")
    resolver = VirtualAssetResolver(asset_roots)
    fps: List[AnatomicalFingerprint] = []
    for rp in race_esps:
        check_cancel()
        if not os.path.isfile(rp):
            emit(f"  [WARN] Race plugin not found: {rp}")
            continue
        emit(f"Scanning race plugin: {os.path.basename(rp)}...")
        found_fps = discover_races_in_plugin(rp, resolver)
        emit(f"  -> {len(found_fps)} gender profile(s) discovered")
        fps.extend(found_fps)

    # Group fingerprints by race -> {gender: fp}
    by_race: Dict[Tuple[str, int, str], Dict[str, AnatomicalFingerprint]] = {}
    for fp in fps:
        by_race.setdefault((fp.plugin, fp.form_id & 0x00FFFFFF, fp.race_edid), {})[fp.gender] = fp

    if not by_race:
        raise RuntimeError(
            "No custom playable adult anthro races with resolvable Head .nif meshes were found in the selected race plugin(s)."
        )

    # Group races that share identical (head_f, eyes_f, head_m, eyes_m) geometry
    geom_groups: Dict[Tuple[str, str, str, str], dict] = {}
    refitter_cache: Dict[Tuple[str, str], AgnosticHeadgearRefitter] = {}

    emit(f"Building anatomical collision hulls for {len(by_race)} race(s)...")
    for (r_plug, r_local, r_edid), gmap in sorted(by_race.items(), key=lambda kv: kv[0][2].lower()):
        check_cancel()
        fp_f = gmap.get("female") or gmap.get("male")
        fp_m = gmap.get("male") or gmap.get("female")
        if not fp_f or not fp_m:
            continue
        ck_f = (fp_f.head_nif.lower(), fp_f.eyes_nif.lower())
        ck_m = (fp_m.head_nif.lower(), fp_m.eyes_nif.lower())
        for ck, fp in ((ck_f, fp_f), (ck_m, fp_m)):
            if ck not in refitter_cache:
                hraw = resolver.read_bytes(fp.head_nif, prefix="meshes")
                eraw = resolver.read_bytes(fp.eyes_nif, prefix="meshes") if fp.eyes_nif else None
                if hraw:
                    rf = AgnosticHeadgearRefitter(hraw, eraw, tweaks=tweaks)
                    refitter_cache[ck] = rf
                    emit(
                        f"  Head hull ready: {os.path.basename(fp.head_nif)} "
                        f"(eyeZ={rf.eye_z:+.1f}, crownZ={rf.seg['crown_z']:.1f}, snoutY={rf.seg['snout_tip_y']:.1f})"
                    )
        if ck_f not in refitter_cache or ck_m not in refitter_cache:
            continue

        gkey = (ck_f[0], ck_f[1], ck_m[0], ck_m[1])
        grp = geom_groups.setdefault(
            gkey,
            {
                "slug": slug(r_edid),
                "rf_f": refitter_cache[ck_f],
                "rf_m": refitter_cache[ck_m],
                "races": [],
            },
        )
        grp["races"].append((r_plug, r_local, r_edid))

    emit(f"Grouped {len(by_race)} race(s) into {len(geom_groups)} unique head geometry group(s).")

    # Load all ARMAs across all gear_esps (cross-master resolvable!)
    all_armas: Dict[Tuple[str, int], Tuple[str, List[str], List[Tuple[bytes, bytes]]]] = {}
    gear_armos_by_plugin: List[Tuple[str, List[str], Dict[int, Tuple[int, List[Tuple[bytes, bytes]]]]]] = []
    emit(f"Scanning {len(gear_esps)} headgear plugin(s)...")
    for gp in gear_esps:
        check_cancel()
        if not os.path.isfile(gp):
            continue
        g_masters, grecs = scan_plugin_records_with_flags(gp, {b"ARMO", b"ARMA"})
        g_bn = os.path.basename(gp)
        for fid, (_fl, subs) in grecs[b"ARMA"].items():
            own, lo = owner_and_local(fid, g_masters, g_bn)
            all_armas[(own.lower(), lo)] = (g_bn, g_masters, subs)
        gear_armos_by_plugin.append((g_bn, g_masters, grecs[b"ARMO"]))

    # Collect unique HumanRace ARMAs referenced by playable wearable headgear ARMOs
    # Keyed by (arma_owner_lower, arma_local) so shared ARMAs (e.g. FlightCap.nif) only create 1 ARMA/group!
    target_armas: Dict[Tuple[str, int], dict] = {}
    matched_armos = 0

    for g_bn, g_masters, armo_map in gear_armos_by_plugin:
        for armo_fid, (fl, subs) in armo_map.items():
            if fl & ARMO_FLAG_NON_PLAYABLE:
                continue
            edid = next((v.rstrip(b"\x00").decode("latin1", "replace") for k, v in subs if k == b"EDID"), "")
            bod2 = next((struct.unpack("<I", v[:4])[0] for k, v in subs if k == b"BOD2" and len(v) >= 4), 0)
            if (bod2 & HEADGEAR_SLOT_MASK) == 0 or (bod2 & 0x00000008):
                continue
            kws = []
            for k, v in subs:
                if k == b"KWDA":
                    kws.extend(struct.unpack(f"<{len(v)//4}I", v))
            if ARMOR_TYPE_POWER_KW in kws:
                continue
            edl = edid.lower()
            if any(bad in edl for bad in ("skin", "powerarmor", "armor_power", "pa_", "supermutant", "dummy", "test", "donotplace", "wig")):
                continue

            # Parse paired (INDX, MODL) entries in exact order
            cur_indx = 0
            pairs: List[Tuple[int, int]] = []
            for k, v in subs:
                if k == b"INDX" and len(v) == 2:
                    cur_indx = struct.unpack("<H", v)[0]
                elif k == b"MODL" and len(v) == 4:
                    pairs.append((cur_indx, struct.unpack("<I", v)[0]))
            if not pairs:
                continue

            existing_custom_races: set = set()
            human_pairs: List[Tuple[int, Tuple[str, int], Tuple[str, List[str], List[Tuple[bytes, bytes]]]]] = []

            for indx, af in pairs:
                own, lo = owner_and_local(af, g_masters, g_bn)
                ent = all_armas.get((own.lower(), lo))
                if not ent:
                    continue
                _ap, _am, asubs = ent
                rnam = next((struct.unpack("<I", av)[0] for ak, av in asubs if ak == b"RNAM" and len(av) == 4), 0)
                adds = [struct.unpack("<I", av)[0] for ak, av in asubs if ak == b"MODL" and len(av) == 4]
                if rnam == HUMAN_RACE_FID or HUMAN_RACE_FID in adds:
                    m2 = next((av.rstrip(b"\x00").decode("latin1", "replace") for ak, av in asubs if ak == b"MOD2"), "")
                    m3 = next((av.rstrip(b"\x00").decode("latin1", "replace") for ak, av in asubs if ak == b"MOD3"), "")
                    if m2 or m3:
                        human_pairs.append((indx, (own.lower(), lo), ent))
                else:
                    if rnam != 0:
                        ro, rl = owner_and_local(rnam, _am, _ap)
                        existing_custom_races.add((ro.lower(), rl))
                    for ar in adds:
                        ro, rl = owner_and_local(ar, _am, _ap)
                        existing_custom_races.add((ro.lower(), rl))

            if not human_pairs:
                continue

            matched_armos += 1
            if max_items > 0 and matched_armos > max_items:
                break

            armo_own, armo_lo = owner_and_local(armo_fid, g_masters, g_bn)
            for indx, arma_key, (a_plug, a_masters, a_subs) in human_pairs:
                entry = target_armas.get(arma_key)
                if entry is None:
                    m2 = next((av.rstrip(b"\x00").decode("latin1", "replace") for ak, av in a_subs if ak == b"MOD2"), "")
                    m3 = next((av.rstrip(b"\x00").decode("latin1", "replace") for ak, av in a_subs if ak == b"MOD3"), "")
                    a_edid = next((av.rstrip(b"\x00").decode("latin1", "replace") for ak, av in a_subs if ak == b"EDID"), "")
                    a_bod2 = next((struct.unpack("<I", av[:4])[0] for ak, av in a_subs if ak == b"BOD2" and len(av) >= 4), bod2)
                    entry = {
                        "arma_plugin": a_plug,
                        "arma_masters": a_masters,
                        "arma_subs": a_subs,
                        "arma_edid": a_edid or edid,
                        "sample_armo_edid": edid,
                        "bod2": bod2 | a_bod2,
                        "male_nif": m2,
                        "female_nif": m3,
                        "linked_armos": [],
                        "existing_custom_races": set(),
                    }
                    target_armas[arma_key] = entry
                link_tup = (armo_own, armo_lo, indx)
                if link_tup not in entry["linked_armos"]:
                    entry["linked_armos"].append(link_tup)
                entry["existing_custom_races"].update(existing_custom_races)

        if max_items > 0 and matched_armos >= max_items:
            break

    os.makedirs(out_dir, exist_ok=True)
    total_armas = len(target_armas)
    emit(f"Found {matched_armos} headgear item(s) ({total_armas} unique ARMA model(s)) -> refitting across {len(geom_groups)} geometry group(s)...")
    if progress_cb is not None:
        progress_cb(0, max(total_armas, 1))

    # Deduplicate refitted NIFs on disk by (geom_group_slug, gender, source_nif_sha1, bod2_category_hint)
    nif_out_cache: Dict[Tuple[str, str, str, int], Tuple[str, dict]] = {}
    arma_specs: List[dict] = []
    qa_rows: List[dict] = []
    nifs_written = 0
    t_loop = time.perf_counter()

    for item_idx, (_arma_key, item) in enumerate(target_armas.items(), 1):
        check_cancel()
        raw_f = resolver.read_bytes(item["female_nif"] or item["male_nif"], prefix="meshes")
        raw_m = resolver.read_bytes(item["male_nif"] or item["female_nif"], prefix="meshes")
        if not raw_f and not raw_m:
            if progress_cb is not None:
                progress_cb(item_idx, max(total_armas, 1))
            continue
        f_bytes = raw_f or raw_m
        m_bytes = raw_m or raw_f
        f_hash = hashlib.sha1(f_bytes).hexdigest()[:12]
        m_hash = hashlib.sha1(m_bytes).hexdigest()[:12]
        same_src_nif = (f_hash == m_hash)

        a_slug = slug(item["arma_edid"]) or slug(item["sample_armo_edid"]) or f"Headgear_{f_hash}"
        f_base = slug(os.path.splitext(os.path.basename(item["female_nif"] or item["male_nif"]))[0]) or a_slug
        m_base = slug(os.path.splitext(os.path.basename(item["male_nif"] or item["female_nif"]))[0]) or a_slug
        last_cat = ""

        for _gkey, grp in geom_groups.items():
            check_cancel()
            # Filter out any race in this group that already has a hand-crafted ARMA on these ARMOs
            eligible_races = [
                (rp, rl, re_) for (rp, rl, re_) in grp["races"]
                if (rp.lower(), rl) not in item["existing_custom_races"]
            ]
            if not eligible_races:
                continue

            g_slug = grp["slug"]
            rf_f: AgnosticHeadgearRefitter = grp["rf_f"]
            rf_m: AgnosticHeadgearRefitter = grp["rf_m"]

            # Female NIF refit (cached per geometry group + source NIF hash + slot mask)
            ck_f = (g_slug, "F", f_hash, item["bod2"] & HEADGEAR_SLOT_MASK)
            if ck_f in nif_out_cache:
                rel_f, st_f = nif_out_cache[ck_f]
            else:
                out_f_bytes, st_f = rf_f.refit_nif_bytes(f_bytes, item["bod2"], edid=item["sample_armo_edid"], allowed_categories=categories)
                if st_f["category"] == "empty" or st_f.get("skipped"):
                    nif_out_cache[ck_f] = ("", st_f)
                    continue
                rel_f = rf"AnthroCore\Headgear\{g_slug}\{f_base}_{f_hash[:6]}_F.nif"
                full_f = os.path.join(out_dir, "Meshes", rel_f)
                os.makedirs(os.path.dirname(full_f), exist_ok=True)
                open(full_f, "wb").write(out_f_bytes)
                nifs_written += 1
                nif_out_cache[ck_f] = (rel_f, st_f)
            if not rel_f:
                continue
            last_cat = st_f["category"]

            # Male NIF refit (reuse female output directly if head refitter & source NIF are identical!)
            if rf_m is rf_f and same_src_nif:
                rel_m, st_m = rel_f, st_f
            else:
                ck_m = (g_slug, "M", m_hash, item["bod2"] & HEADGEAR_SLOT_MASK)
                if ck_m in nif_out_cache:
                    rel_m, st_m = nif_out_cache[ck_m]
                else:
                    out_m_bytes, st_m = rf_m.refit_nif_bytes(m_bytes, item["bod2"], edid=item["sample_armo_edid"], allowed_categories=categories)
                    if st_m["category"] == "empty" or st_m.get("skipped"):
                        rel_m, st_m = rel_f, st_f
                    else:
                        rel_m = rf"AnthroCore\Headgear\{g_slug}\{m_base}_{m_hash[:6]}_M.nif"
                        full_m = os.path.join(out_dir, "Meshes", rel_m)
                        os.makedirs(os.path.dirname(full_m), exist_ok=True)
                        open(full_m, "wb").write(out_m_bytes)
                        nifs_written += 1
                    nif_out_cache[ck_m] = (rel_m, st_m)

            arma_specs.append({
                "edid": f"AC_{g_slug}_{a_slug}_AA",
                "races": eligible_races,
                "src_arma_plugin": item["arma_plugin"],
                "src_arma_masters": item["arma_masters"],
                "src_arma_subs": item["arma_subs"],
                "rel_f": rel_f,
                "rel_m": rel_m,
                "linked_armos": item["linked_armos"],
            })

            qa_rows.append({
                "group": g_slug,
                "races": len(eligible_races),
                "item": item["sample_armo_edid"],
                "arma": item["arma_edid"],
                "category": st_f["category"],
                "min_clearance": min(st_f["min_clearance"], st_m["min_clearance"]),
                "pct_penetrating": max(st_f["pct_penetrating"], st_m["pct_penetrating"]),
            })

        if progress_cb is not None:
            progress_cb(item_idx, max(total_armas, 1))
        elapsed = time.perf_counter() - t_loop
        eta = (elapsed / item_idx) * (total_armas - item_idx) if item_idx > 0 else 0.0
        cat_tag = f" ({last_cat})" if last_cat else " (skipped)"
        emit(
            f"  [{item_idx:3d}/{total_armas}] {item['sample_armo_edid']}{cat_tag} | "
            f"{nifs_written} NIFs | {int(elapsed)}s elapsed, ~{int(eta)}s left"
        )

    emit(f"Writing ESL ARMA plugin(s) & F4SE linker manifest ({len(arma_specs)} ARMAs, {time.perf_counter()-t_start:.1f}s)...")

    # Auto-shard into strictly ESL-flagged (<= 2000 ARMAs) ARMA-only plugins
    esp_paths: List[str] = []
    all_links: List[Tuple[str, int, int, str, int]] = []
    for shard_idx in range(0, max(1, len(arma_specs)), MAX_ARMAS_PER_ESL):
        chunk = arma_specs[shard_idx:shard_idx + MAX_ARMAS_PER_ESL]
        if not chunk:
            continue
        shard_num = shard_idx // MAX_ARMAS_PER_ESL + 1
        esp_name = f"{patch_esp_base}.esp" if shard_num == 1 else f"{patch_esp_base}_{shard_num:02d}.esp"
        ep, links = write_esl_arma_shard(out_dir, esp_name, chunk)
        esp_paths.append(ep)
        all_links.extend(links)

    # Write F4SE runtime linker manifest (Data/F4SE/Plugins/AnthroCore/headgear/<patch_esp_base>.txt)
    manifest_dir = os.path.join(out_dir, "F4SE", "Plugins", "AnthroCore", "headgear")
    os.makedirs(manifest_dir, exist_ok=True)
    manifest_path = os.path.join(manifest_dir, f"{patch_esp_base}.txt")
    with open(manifest_path, "w", encoding="utf-8", newline="\n") as mf:
        mf.write(f"# AnthroCore Zero-Conflict Headgear Runtime Linker Manifest ({patch_esp_base})\n")
        mf.write("# Format: armo_plugin|armo_local_hex|indx|arma_plugin|arma_local_hex\n")
        for armo_plug, armo_lo, indx, arma_plug, arma_lo in all_links:
            mf.write(f"{armo_plug}|{armo_lo:08X}|{indx}|{arma_plug}|{arma_lo:08X}\n")

    unique_armos = {(ap.lower(), al) for ap, al, _i, _p2, _l2 in all_links}
    return {
        "esp_paths": esp_paths,
        "manifest_path": manifest_path,
        "esl_flagged": True,
        "races_processed": len(by_race),
        "geometry_groups": len(geom_groups),
        "items_refitted": len(unique_armos),
        "arma_created": len(arma_specs),
        "links_written": len(all_links),
        "nifs_written": nifs_written,
        "qa": qa_rows,
    }


def format_build_summary(summary: dict) -> str:
    lines = [
        f"AnthroCore Headgear Refit complete: races={summary['races_processed']} ({summary['geometry_groups']} geom groups), "
        f"ARMOs={summary['items_refitted']}, ARMAs={summary['arma_created']}, NIFs={summary['nifs_written']}, "
        f"ESLs={len(summary['esp_paths'])}, links={summary['links_written']}"
    ]
    for ep in summary["esp_paths"]:
        lines.append(f"  ESL -> {ep}")
    lines.append(f"  Manifest -> {summary['manifest_path']}")
    if summary["qa"]:
        pens = [r["pct_penetrating"] for r in summary["qa"]]
        clears = [r["min_clearance"] for r in summary["qa"]]
        lines.append(
            f"  QA ({len(summary['qa'])} ARMA fits): median_pen={np.median(pens):.2f}%, "
            f"worst_pen={max(pens):.2f}%, median_min_clear={np.median(clears):.3f}"
        )
        by_cat: Dict[str, List[dict]] = {}
        for r in summary["qa"]:
            by_cat.setdefault(r["category"], []).append(r)
        for cat, rows in sorted(by_cat.items()):
            cpens = [x["pct_penetrating"] for x in rows]
            cclears = [x["min_clearance"] for x in rows]
            lines.append(
                f"    {cat:12s}: {len(rows):4d} fits | median_pen={np.median(cpens):.2f}% "
                f"worst_pen={max(cpens):.2f}% median_clear={np.median(cclears):+.3f}"
            )
        worst = sorted(summary["qa"], key=lambda r: (-r["pct_penetrating"], r["min_clearance"]))[:10]
        lines.append("  Top 10 tightest fits:")
        for r in worst:
            lines.append(
                f"    [{r['group']:20s}] {r['item']:34s} ({r['category']:11s}) "
                f"minClear={r['min_clearance']:+.2f} pen={r['pct_penetrating']:.1f}%"
            )
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser(description="AnthroCore Zero-Conflict Race-Agnostic Headgear Refitter")
    ap.add_argument("--race-esp", action="append", required=True, help="Plugin(s) defining custom playable races")
    ap.add_argument("--gear-esp", action="append", default=[], help="Plugin(s) defining headgear (defaults to Fallout4.esm + all present DLCs)")
    ap.add_argument("--asset-root", action="append", default=[], help="Extra loose/BA2 asset folders")
    ap.add_argument("--fo4-data", default=FO4_DATA_DEFAULT)
    ap.add_argument("--out-dir", required=True, help="Output staging directory for ESL plugin(s), manifest, and refitted NIFs")
    ap.add_argument("--patch-name", default="AnthroCore_HeadgearRefits", help="Base name for ESL plugin(s) and manifest")
    ap.add_argument("--max-items", type=int, default=0, help="Limit number of headgear ARMOs (0 = all)")
    ap.add_argument("--categories", default="", help="Comma-separated filter: eyewear,mask,hat,full_helmet")
    ap.add_argument("--offset-x", type=float, default=0.0, help="Manual X offset (left/right) in FO4 units")
    ap.add_argument("--offset-y", type=float, default=0.0, help="Manual Y offset (back/forward) in FO4 units")
    ap.add_argument("--offset-z", type=float, default=0.0, help="Manual Z offset (down/up) in FO4 units")
    ap.add_argument("--scale-mult", type=float, default=1.0, help="Manual uniform scale multiplier (default 1.0)")
    ap.add_argument("--snout-mult", type=float, default=1.0, help="Snout push multiplier (default 1.0)")
    ap.add_argument("--clearance-add", type=float, default=0.0, help="Additional collision clearance margin in FO4 units")
    args = ap.parse_args()

    gear_esps = list(args.gear_esp)
    if not gear_esps:
        for esm in BETHESDA_GEAR_ESMS:
            p = os.path.join(args.fo4_data, esm)
            if os.path.isfile(p):
                gear_esps.append(p)

    roots = list(args.asset_root)
    for ep in list(args.race_esp) + gear_esps:
        d = os.path.dirname(os.path.abspath(ep))
        if d not in roots:
            roots.append(d)
    if os.path.isdir(args.fo4_data) and args.fo4_data not in roots:
        roots.append(args.fo4_data)

    cats = {c.strip().lower() for c in args.categories.split(",") if c.strip()} or None
    tweaks = {
        "offset_x": args.offset_x,
        "offset_y": args.offset_y,
        "offset_z": args.offset_z,
        "scale_mult": args.scale_mult,
        "snout_mult": args.snout_mult,
        "clearance_add": args.clearance_add,
    }
    summary = build_headgear_patch(
        args.race_esp, gear_esps, roots, args.out_dir,
        max_items=args.max_items, categories=cats, patch_esp_base=args.patch_name, tweaks=tweaks,
    )
    print(format_build_summary(summary), end="", flush=True)


if __name__ == "__main__":
    main()
