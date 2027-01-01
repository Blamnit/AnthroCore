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
import zlib
from typing import Dict, List, Optional, Sequence, Tuple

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
ARMA_SINGLE_FID_TAGS = {b"MO2S", b"MO3S", b"NAM0", b"NAM1", b"SNDD", b"ONAM"}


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


def compute_head_bone_weights(nf: NifFile, ts: dict, v_hs: np.ndarray) -> np.ndarray:
    """
    Returns per-vertex weight [0..1] indicating how strongly each vertex belongs to the head
    (vs. chest/shoulders/breast/collarbone drapes), combined with a torso Z-floor safety taper.
    """
    z_floor = smoothstep(-8.5, -4.0, v_hs[:, 2])
    if ts["skin"] >= 0:
        sk = parse_skin_instance(nf, ts["skin"])
        bnames = sk["bone_names"]
        head_bone_mask = np.array([("head" in bn.lower()) for bn in bnames], dtype=bool)
        if np.any(head_bone_mask) and len(ts["weights"]) == len(v_hs):
            w = np.asarray(ts["weights"], dtype=np.float32)
            bidx = np.asarray(ts["bone_indices"], dtype=np.int32)
            hw = np.sum(w * head_bone_mask[np.clip(bidx, 0, len(bnames) - 1)], axis=1)
            return np.clip(hw, 0.0, 1.0) * z_floor
    return z_floor


def detect_shape_z_offset(nf: NifFile, ts: dict, v: np.ndarray) -> float:
    if ts["skin"] >= 0:
        sk = parse_skin_instance(nf, ts["skin"])
        bd = parse_bone_data(nf, sk["bone_data_idx"])
        for bn in ("HEAD", "Head_skin"):
            if bn in sk["bone_names"]:
                bi = sk["bone_names"].index(bn)
                R = np.array(bd[bi]["rot"], dtype=np.float32).reshape(3, 3)
                t = np.array(bd[bi]["trans"], dtype=np.float32)
                sc = float(bd[bi]["scale"])
                wpos = -R.T @ t / max(sc, 1e-6)
                if wpos[2] > 60.0:
                    return float(wpos[2])
                return 0.0
    if float(np.percentile(v[:, 2], 50)) > 60.0:
        return VANILLA_HEAD_Z_WORLD
    return 0.0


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


class AgnosticHeadgearRefitter:
    """Geometry-aware refitter initialized purely from a race's Head.nif + optional Eyes.nif."""

    def __init__(self, head_nif_bytes: bytes, eyes_nif_bytes: Optional[bytes] = None):
        head_v, head_n, _head_t = extract_nif_vertices_headspace(head_nif_bytes)
        eyes_v = None
        if eyes_nif_bytes:
            eyes_v, _, _ = extract_nif_vertices_headspace(eyes_nif_bytes)

        self.seg = segment_head_anatomy(head_v, eyes_v)
        self.head_v = head_v
        self.head_n = head_n
        is_ear = self.seg["is_ear"]
        self.skull_v, self.skull_n = voxel_downsample_surface(head_v[~is_ear], head_n[~is_ear], voxel_size=0.18)
        self.ear_v, self.ear_n = voxel_downsample_surface(head_v[is_ear], head_n[is_ear], voxel_size=0.18)
        self.eye_x = 0.5 * (abs(self.seg["eye_l"][0]) + abs(self.seg["eye_r"][0]))
        self.eye_y = 0.5 * (self.seg["eye_l"][1] + self.seg["eye_r"][1])
        self.eye_z = 0.5 * (self.seg["eye_l"][2] + self.seg["eye_r"][2])
        self.head_pivot = np.array([0.0, 0.2, 2.5], dtype=np.float32)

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
        pmin = pts.min(axis=0) - 5.5
        pmax = pts.max(axis=0) + 5.5
        in_box = np.all((ref_v >= pmin) & (ref_v <= pmax), axis=1)
        if not np.any(in_box):
            return pts, 99.0, 0.0
        sub_v = ref_v[in_box]
        sub_n = ref_n[in_box]
        u, v_adj, deg = build_vertex_adjacency(len(pts), tris)
        cur = pts.copy()
        wmask = np.ones(len(pts), dtype=np.float32) if weight_mask is None else np.clip(weight_mask, 0.0, 1.0)
        for _ in range(iters):
            idx, d2 = chunked_nearest(cur, sub_v)
            nearest = sub_v[idx]
            nrm = sub_n[idx]
            delta = cur - nearest
            sdist = np.sum(delta * nrm, axis=1)
            dist = np.sqrt(d2)
            close = (dist < 3.8) & (wmask > 0.05)
            pen = close & (sdist < clearance)
            if not np.any(pen):
                break
            push_mag = np.where(pen, np.clip(clearance - sdist, 0.0, 4.5), 0.0) * wmask
            rad = cur - self.head_pivot[None, :]
            rad_n = rad / np.maximum(np.linalg.norm(rad, axis=1, keepdims=True), 1e-6)
            push_dir = 0.65 * nrm + 0.35 * rad_n
            push_dir /= np.maximum(np.linalg.norm(push_dir, axis=1, keepdims=True), 1e-6)
            disp = push_dir * push_mag[:, None]
            if smooth_iters > 0 and len(u) > 0:
                disp = smooth_field(disp, u, v_adj, deg, iters=smooth_iters, alpha=0.45)
                disp[pen] = np.maximum(np.linalg.norm(disp[pen], axis=1, keepdims=True), push_mag[pen, None] * 0.85) * push_dir[pen]
                disp *= wmask[:, None]
            cur = cur + disp

        idx_f, d2_f = chunked_nearest(cur, sub_v)
        sdist_f = np.sum((cur - sub_v[idx_f]) * sub_n[idx_f], axis=1)
        close_f = (np.sqrt(d2_f) < 3.2) & (wmask > 0.25)
        if np.any(close_f):
            min_clear = float(np.min(sdist_f[close_f]))
            pct_pen = float(100.0 * np.mean(sdist_f[close_f] < 0.0))
        else:
            min_clear, pct_pen = 5.0, 0.0
        return cur, min_clear, pct_pen

    def _warp_eyewear(self, v: np.ndarray, head_w: np.ndarray) -> np.ndarray:
        out = v.copy()
        sx = np.clip(self.eye_x / VANILLA_EYE_X, 0.85, 1.35)
        dy = self.eye_y - VANILLA_EYE_Y
        dz = self.eye_z - VANILLA_EYE_Z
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
        out[:, 2] += head_w * (dz_eye * 0.65)

        front_band = (head_w > 0.5) & (out[:, 2] >= self.eye_z - 5.5) & (out[:, 2] <= self.eye_z + 2.0) & (np.abs(out[:, 0]) < 4.5)
        mask_front_y = float(np.percentile(out[front_band, 1], 95)) if np.any(front_band) else VANILLA_NOSE_TIP_Y
        needed_push = max(0.0, (self.seg["snout_tip_y"] + 0.65) - mask_front_y)
        if needed_push > 0.05:
            front_w = smoothstep(self.eye_y - 2.5, self.eye_y + 2.0, out[:, 1])
            z_w = smoothstep(self.eye_z - 6.5, self.eye_z - 3.0, out[:, 2]) * (1.0 - smoothstep(self.eye_z + 1.2, self.eye_z + 3.8, out[:, 2]))
            center_w = 1.0 - smoothstep(2.8, 6.5, np.abs(out[:, 0]))
            mask_w = head_w * front_w * z_w * (0.35 + 0.65 * center_w)
            out[:, 1] += mask_w * needed_push

            snout_tip_dz = self.seg["snout_tip_z"] - (self.eye_z - 1.8)
            out[:, 2] += mask_w * center_w * np.clip(snout_tip_dz * 0.35, -1.5, 1.5)
        return out

    def _warp_hat(self, v: np.ndarray, head_w: np.ndarray, full_helmet: bool) -> np.ndarray:
        out = v.copy()
        dz_crown = self.seg["crown_z"] - VANILLA_CROWN_Z
        crown_w = head_w * smoothstep(self.eye_z - 1.0, self.eye_z + 4.0, out[:, 2])
        out[:, 2] += crown_w * np.clip(dz_crown, -1.6, 2.5)

        cheek_ratio = np.clip(self.seg["cheek_half_w"] / 6.8, 0.95, 1.25)
        if cheek_ratio > 1.01:
            side_w = head_w * smoothstep(3.0, 6.5, np.abs(out[:, 0]))
            out[:, 0] *= 1.0 + (cheek_ratio - 1.0) * 0.55 * side_w

        if full_helmet:
            # Measure how far forward this helmet's own faceplate already extends so already-snouted
            # masks (Pack Buffalo/Elephant/Crow, gas masks, robot helmets) keep their vanilla shape!
            front_band = (head_w > 0.5) & (out[:, 2] >= self.eye_z - 5.5) & (out[:, 2] <= self.eye_z + 2.5) & (np.abs(out[:, 0]) < 4.5)
            helmet_front_y = float(np.percentile(out[front_band, 1], 95)) if np.any(front_band) else VANILLA_NOSE_TIP_Y
            needed_push = max(0.0, (self.seg["snout_tip_y"] + 0.65) - helmet_front_y)
            if needed_push > 0.05:
                y_w = smoothstep(self.eye_y - 1.2, self.eye_y + 2.6, out[:, 1])
                z_w = (
                    smoothstep(self.eye_z - 5.8, self.eye_z - 2.2, out[:, 2])
                    * (1.0 - smoothstep(self.eye_z + 0.8, self.eye_z + 3.6, out[:, 2]))
                )
                snout_hw = max(2.2, float(self.seg.get("snout_half_w", 2.4)))
                cheek_hw = max(snout_hw + 2.6, float(self.seg.get("cheek_half_w", 6.2)) * 0.88)
                x_w = 1.0 - smoothstep(snout_hw, cheek_hw, np.abs(out[:, 0]))
                face_w = head_w * y_w * z_w * x_w
                out[:, 1] += face_w * needed_push
                snout_tip_dz = self.seg["snout_tip_z"] - (self.eye_z - 1.5)
                out[:, 2] += face_w * np.clip(snout_tip_dz * 0.25, -1.2, 1.2)
        return out

    def _collide_shape(self, warped: np.ndarray, tris: np.ndarray, head_w: np.ndarray, cat: str) -> Tuple[np.ndarray, float, float]:
        if cat == "eyewear":
            return self._resolve_collision(warped, tris, self.skull_v, self.skull_n, clearance=0.35, iters=3, smooth_iters=3, weight_mask=None)
        if cat == "mask":
            return self._resolve_collision(warped, tris, self.skull_v, self.skull_n, clearance=0.45, iters=4, smooth_iters=4, weight_mask=head_w)

        full_helmet = (cat == "full_helmet")
        out, min_c, pct_p = self._resolve_collision(warped, tris, self.skull_v, self.skull_n, clearance=0.45, iters=3, smooth_iters=5, weight_mask=head_w)
        if self.seg["has_protruding_ears"] and len(self.ear_v) > 0:
            if full_helmet:
                ear_mask = self.ear_v[:, 2] <= (self.seg["crown_z"] + 2.8)
                ear_sub = self.ear_v[ear_mask]
                ear_sub_n = self.ear_n[ear_mask]
                if len(ear_sub) > 10:
                    out, min_e, pct_e = self._resolve_collision(out, tris, ear_sub, ear_sub_n, clearance=0.50, iters=3, smooth_iters=5, weight_mask=head_w)
                    min_c = min(min_c, min_e)
                    pct_p = max(pct_p, pct_e)
            else:
                ear_mask = self.ear_v[:, 2] < (self.seg["crown_z"] + 1.5)
                ear_base = self.ear_v[ear_mask]
                ear_base_n = self.ear_n[ear_mask]
                if len(ear_base) > 10:
                    out, _, _ = self._resolve_collision(out, tris, ear_base, ear_base_n, clearance=0.25, iters=2, smooth_iters=4, weight_mask=head_w)
        return out, min_c, pct_p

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
                zoff = detect_shape_z_offset(nf, ts, v)
                v_hs = v.copy()
                if zoff > 0.0:
                    v_hs[:, 2] -= zoff
                head_w = compute_head_bone_weights(nf, ts, v_hs)
                all_hs.append(v_hs)
                shapes.append((i, ts, zoff, v_hs, head_w))

        if not shapes:
            return nif_bytes, {"category": "empty", "min_clearance": 99.0, "pct_penetrating": 0.0}

        cat = classify_headgear(bod2, np.vstack(all_hs), edid=edid)
        if allowed_categories and cat not in allowed_categories:
            return nif_bytes, {"category": cat, "skipped": True, "min_clearance": 99.0, "pct_penetrating": 0.0}

        # Step 1: Apply identical analytical warp to every shape
        warped_list: List[np.ndarray] = []
        for _idx, _ts, _zoff, v_hs, head_w in shapes:
            if cat == "eyewear":
                w = self._warp_eyewear(v_hs, head_w)
            elif cat == "mask":
                w = self._warp_mask(v_hs, head_w)
            else:
                w = self._warp_hat(v_hs, head_w, full_helmet=(cat == "full_helmet"))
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

        for si, ((idx, ts, zoff, _v_hs, head_w), w) in enumerate(zip(shapes, warped_list)):
            if is_accessory[si]:
                continue
            tris = np.asarray(ts["tris"], dtype=np.int32)
            new_hs, mc, pp = self._collide_shape(w, tris, head_w, cat)
            final_list[si] = new_hs
            primary_pre.append(w)
            primary_disp.append(new_hs - w)
            worst_clear = min(worst_clear, mc)
            worst_pen = max(worst_pen, pp)

        # Step 3: Propagate parent collision displacement to small accessory shapes (glass lenses, helmet lights)
        if primary_pre and any(is_accessory):
            ref_pre = np.vstack(primary_pre)
            ref_disp = np.vstack(primary_disp)
            for si, ((idx, ts, zoff, _v_hs, head_w), w) in enumerate(zip(shapes, warped_list)):
                if not is_accessory[si]:
                    continue
                nidx, nd2 = chunked_nearest(w, ref_pre)
                ndist = np.sqrt(nd2)
                weight = (1.0 - smoothstep(1.5, 4.0, ndist))[:, None]
                carried = w + ref_disp[nidx] * weight
                tris = np.asarray(ts["tris"], dtype=np.int32)
                wmask = None if cat == "eyewear" else head_w
                new_hs, _mc, _pp = self._resolve_collision(carried, tris, self.skull_v, self.skull_n, clearance=0.20, iters=1, smooth_iters=2, weight_mask=wmask)
                final_list[si] = new_hs

        total_verts = 0
        for (idx, ts, zoff, _v_hs, _head_w), new_hs in zip(shapes, final_list):
            assert new_hs is not None
            total_verts += len(new_hs)
            new_v = new_hs.copy()
            if zoff > 0.0:
                new_v[:, 2] += zoff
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
    masters: List[str] = ["Fallout4.esm"]
    master_idx: Dict[str, int] = {"fallout4.esm": 0}

    def ensure_master(plug_name: str) -> int:
        kl = plug_name.lower()
        if kl not in master_idx:
            master_idx[kl] = len(masters)
            masters.append(plug_name)
        return master_idx[kl]

    # Pre-register all required masters from race plugins and ARMA FormID subrecords
    for sp in arma_specs:
        for r_plug, _r_lo, _r_edid in sp["races"]:
            ensure_master(r_plug)
        for k, v in sp["src_arma_subs"]:
            if k in ARMA_SINGLE_FID_TAGS and len(v) == 4:
                raw_fid = struct.unpack("<I", v)[0]
                if raw_fid != 0:
                    own, _lo = owner_and_local(raw_fid, sp["src_arma_masters"], sp["src_arma_plugin"])
                    ensure_master(own)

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
            elif k == b"MOD3":
                new_subs.append((k, zstr(sp["rel_f"])))
            elif k in (b"MO2T", b"MO3T", b"MOD4", b"MO4T", b"MOD5", b"MO5T"):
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

        if not has_dnam:
            new_subs.append((b"DNAM", struct.pack("<BBHBBHf", 1, 1, 0, 0, 0, 0, 0.0)))

        # Emit sibling races sharing this exact head geometry into Additional Races (MODL)
        for arf in add_rfids:
            new_subs.append((b"MODL", struct.pack("<I", arf)))

        arma_blobs.append(pack_rec(b"ARMA", arma_fid, new_subs))

        for armo_plug, armo_local, indx in sp["linked_armos"]:
            manifest_links.append((armo_plug, armo_local, indx, esp_name, arma_local))

    tes4_subs = [
        (b"HEDR", struct.pack("<fII", 1.0, len(arma_blobs) + 1, next_local)),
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
) -> dict:
    """
    End-to-end race-agnostic headgear refit builder:
      1) Auto-discovers all playable adult custom races from race_esps (zero JSON!)
      2) Groups races sharing identical (Head.nif, Eyes.nif) geometry so zero duplicate NIFs/ARMAs are created
      3) Scans playable headgear ARMOs + multi-ARMA links across all gear_esps (cross-master safe)
      4) Refits female/male headgear NIFs per geometry group (deduplicated per source NIF + category)
      5) Emits zero-conflict ESL ARMA-only plugin(s) + F4SE runtime linker manifest
    """
    resolver = VirtualAssetResolver(asset_roots)
    fps: List[AnatomicalFingerprint] = []
    for rp in race_esps:
        fps.extend(discover_races_in_plugin(rp, resolver))

    # Group fingerprints by race -> {gender: fp}
    by_race: Dict[Tuple[str, int, str], Dict[str, AnatomicalFingerprint]] = {}
    for fp in fps:
        by_race.setdefault((fp.plugin, fp.form_id & 0x00FFFFFF, fp.race_edid), {})[fp.gender] = fp

    # Group races that share identical (head_f, eyes_f, head_m, eyes_m) geometry
    geom_groups: Dict[Tuple[str, str, str, str], dict] = {}
    refitter_cache: Dict[Tuple[str, str], AgnosticHeadgearRefitter] = {}

    for (r_plug, r_local, r_edid), gmap in sorted(by_race.items(), key=lambda kv: kv[0][2].lower()):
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
                    refitter_cache[ck] = AgnosticHeadgearRefitter(hraw, eraw)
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

    # Load all ARMAs across all gear_esps (cross-master resolvable!)
    all_armas: Dict[Tuple[str, int], Tuple[str, List[str], List[Tuple[bytes, bytes]]]] = {}
    gear_armos_by_plugin: List[Tuple[str, List[str], Dict[int, Tuple[int, List[Tuple[bytes, bytes]]]]]] = []
    for gp in gear_esps:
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

    # Deduplicate refitted NIFs on disk by (geom_group_slug, gender, source_nif_sha1, bod2_category_hint)
    nif_out_cache: Dict[Tuple[str, str, str, int], Tuple[str, dict]] = {}
    arma_specs: List[dict] = []
    qa_rows: List[dict] = []
    nifs_written = 0

    for _arma_key, item in target_armas.items():
        raw_f = resolver.read_bytes(item["female_nif"] or item["male_nif"], prefix="meshes")
        raw_m = resolver.read_bytes(item["male_nif"] or item["female_nif"], prefix="meshes")
        if not raw_f and not raw_m:
            continue
        f_bytes = raw_f or raw_m
        m_bytes = raw_m or raw_f
        f_hash = hashlib.sha1(f_bytes).hexdigest()[:12]
        m_hash = hashlib.sha1(m_bytes).hexdigest()[:12]
        same_src_nif = (f_hash == m_hash)

        a_slug = slug(item["arma_edid"]) or slug(item["sample_armo_edid"]) or f"Headgear_{f_hash}"
        f_base = slug(os.path.splitext(os.path.basename(item["female_nif"] or item["male_nif"]))[0]) or a_slug
        m_base = slug(os.path.splitext(os.path.basename(item["male_nif"] or item["female_nif"]))[0]) or a_slug

        for _gkey, grp in geom_groups.items():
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
    summary = build_headgear_patch(
        args.race_esp, gear_esps, roots, args.out_dir,
        max_items=args.max_items, categories=cats, patch_esp_base=args.patch_name,
    )
    print(
        f"AnthroCore Headgear Refit complete: races={summary['races_processed']} ({summary['geometry_groups']} geom groups), "
        f"ARMOs={summary['items_refitted']}, ARMAs={summary['arma_created']}, NIFs={summary['nifs_written']}, "
        f"ESLs={len(summary['esp_paths'])}, links={summary['links_written']}"
    )
    for ep in summary["esp_paths"]:
        print(f"  ESL -> {ep}")
    print(f"  Manifest -> {summary['manifest_path']}")
    if summary["qa"]:
        pens = [r["pct_penetrating"] for r in summary["qa"]]
        clears = [r["min_clearance"] for r in summary["qa"]]
        print(f"  QA ({len(summary['qa'])} ARMA fits): median_pen={np.median(pens):.2f}%, worst_pen={max(pens):.2f}%, median_min_clear={np.median(clears):.3f}")
        by_cat: Dict[str, List[dict]] = {}
        for r in summary["qa"]:
            by_cat.setdefault(r["category"], []).append(r)
        for cat, rows in sorted(by_cat.items()):
            cpens = [x["pct_penetrating"] for x in rows]
            cclears = [x["min_clearance"] for x in rows]
            print(f"    {cat:12s}: {len(rows):4d} fits | median_pen={np.median(cpens):.2f}% worst_pen={max(cpens):.2f}% median_clear={np.median(cclears):+.3f}")
        worst = sorted(summary["qa"], key=lambda r: (-r["pct_penetrating"], r["min_clearance"]))[:10]
        print("  Top 10 tightest fits:")
        for r in worst:
            print(f"    [{r['group']:20s}] {r['item']:34s} ({r['category']:11s}) minClear={r['min_clearance']:+.2f} pen={r['pct_penetrating']:.1f}%")


if __name__ == "__main__":
    main()
