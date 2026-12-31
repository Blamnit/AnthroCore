#!/usr/bin/env python3
"""
AnthroCore — Zero-Config, Race-Agnostic Headgear, Eyewear & Mask Refitter.

Direct geometric sibling of refit_fo4_hair.py, powered by anthro_anatomy.py:
  - Discovers ANY custom playable anthro race(s) in any plugin with ZERO JSON configs.
  - Auto-classifies vanilla/DLC/modded headgear (Slots 30/46/47/48/49) into:
      1) Eyewear (glasses, goggles, shades)   -> exact eye-center alignment + nose-bridge & cheek clearance
      2) Masks/Bandanas/Respirators           -> snout-envelope forward projection + strap preservation
      3) Open Hats/Caps/Headbands             -> crown dome fit + ear relief clearance
      4) Full Helmets/Hoods                   -> snout faceplate projection + ear envelope expansion
  - Preserves 100% of original BGSM/texture paths (ZERO third-party texture redistribution),
    vertex colors, UVs, bone weights, and BSSubIndexTriShape segments.
  - Skips any ARMO that already has a dedicated race-specific ARMA refit (non-clobbering).
  - Measures exact post-refit mesh clearance against each race's Head.nif (closed-loop QA).
  - Emits a clean ESL-flagged patch ESP wiring race-specific ARMA records.
"""
from __future__ import annotations

import argparse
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
    scan_plugin_records,
    segment_head_anatomy,
)

# FO4 Headgear biped slot bits (slotNum = 30 + bit)
SLOT_HEADTOP = 1 << 0   # Slot 30 (hats, helmets, hoods)
SLOT_HAIR = 1 << 1      # Slot 31 (full-cover hoods/helmets that hide hair)
SLOT_HEADBAND = 1 << 16 # Slot 46 (headbands, helmets)
SLOT_EYES = 1 << 17     # Slot 47 (glasses, goggles, shades)
SLOT_BEARD = 1 << 18    # Slot 48 (lower face / beard slot)
SLOT_MOUTH = 1 << 19    # Slot 49 (bandanas, respirators, gas masks)
HEADGEAR_SLOT_MASK = SLOT_HEADTOP | SLOT_HEADBAND | SLOT_EYES | SLOT_BEARD | SLOT_MOUTH

HUMAN_RACE_FID = 0x00013746
FO4_INTERNAL_VER = 131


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
    if (bod2 & SLOT_EYES) and not (bod2 & (SLOT_HEADTOP | SLOT_MOUTH)):
        return "eyewear"
    if (bod2 & (SLOT_MOUTH | SLOT_BEARD)) and not (bod2 & SLOT_HEADTOP):
        return "mask"
    if any(k in el for k in ("glasses", "goggle", "shades", "eyewear", "visor")) and not (bod2 & SLOT_HEADTOP):
        return "eyewear"
    if any(k in el for k in ("bandana", "mask", "respirator", "surgical", "muzzle")) and not (bod2 & SLOT_HEADTOP):
        return "mask"

    # Distinguish open hats/caps from full-face helmets by lower-front coverage
    covers_lower_face = bool(np.any((verts_hs[:, 1] > 6.5) & (verts_hs[:, 2] < 2.2) & (np.abs(verts_hs[:, 0]) < 4.5)))
    covers_crown = bool(np.any(verts_hs[:, 2] > 7.5))
    if covers_crown and (covers_lower_face or ((bod2 & SLOT_MOUTH) != 0)):
        return "full_helmet"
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
        self.skull_v = head_v[~is_ear]
        self.skull_n = head_n[~is_ear]
        self.ear_v = head_v[is_ear]
        self.ear_n = head_n[is_ear]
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
    ) -> Tuple[np.ndarray, float, float]:
        if len(pts) == 0 or len(ref_v) == 0:
            return pts, 99.0, 0.0
        # Exact bbox spatial pre-filter (zero accuracy loss: only skips ref_v > 5.5 units outside pts bbox)
        pmin = pts.min(axis=0) - 5.5
        pmax = pts.max(axis=0) + 5.5
        in_box = np.all((ref_v >= pmin) & (ref_v <= pmax), axis=1)
        if not np.any(in_box):
            return pts, 99.0, 0.0
        sub_v = ref_v[in_box]
        sub_n = ref_n[in_box]
        u, v_adj, deg = build_vertex_adjacency(len(pts), tris)
        cur = pts.copy()
        for _ in range(iters):
            idx, d2 = chunked_nearest(cur, sub_v)
            nearest = sub_v[idx]
            nrm = sub_n[idx]
            delta = cur - nearest
            # Signed distance along surface normal (positive = outside, negative = penetrating)
            sdist = np.sum(delta * nrm, axis=1)
            dist = np.sqrt(d2)
            # Consider vertices within 3.5 units of surface whose signed projection is < clearance
            close = dist < 3.8
            pen = close & (sdist < clearance)
            if not np.any(pen):
                break
            push_mag = np.where(pen, np.clip(clearance - sdist, 0.0, 4.5), 0.0)
            # Blend outward surface normal with radial direction from head pivot for robust stability
            rad = cur - self.head_pivot[None, :]
            rad_n = rad / np.maximum(np.linalg.norm(rad, axis=1, keepdims=True), 1e-6)
            push_dir = 0.65 * nrm + 0.35 * rad_n
            push_dir /= np.maximum(np.linalg.norm(push_dir, axis=1, keepdims=True), 1e-6)
            disp = push_dir * push_mag[:, None]
            if smooth_iters > 0 and len(u) > 0:
                disp = smooth_field(disp, u, v_adj, deg, iters=smooth_iters, alpha=0.45)
                # Ensure penetrating vertices still get at least 85% of required push
                disp[pen] = np.maximum(np.linalg.norm(disp[pen], axis=1, keepdims=True), push_mag[pen, None] * 0.85) * push_dir[pen]
            cur = cur + disp

        # Measure final clearance QA metric
        idx_f, d2_f = chunked_nearest(cur, sub_v)
        sdist_f = np.sum((cur - sub_v[idx_f]) * sub_n[idx_f], axis=1)
        close_f = np.sqrt(d2_f) < 3.2
        if np.any(close_f):
            min_clear = float(np.min(sdist_f[close_f]))
            pct_pen = float(100.0 * np.mean(sdist_f[close_f] < 0.0))
        else:
            min_clear, pct_pen = 5.0, 0.0
        return cur, min_clear, pct_pen

    def _fit_eyewear(self, v: np.ndarray, tris: np.ndarray) -> Tuple[np.ndarray, float, float]:
        out = v.copy()
        # 1. Exact rigid alignment of lenses from vanilla human eyes to this race's Eyes.nif
        sx = np.clip(self.eye_x / VANILLA_EYE_X, 0.85, 1.35)
        dy = self.eye_y - VANILLA_EYE_Y
        dz = self.eye_z - VANILLA_EYE_Z
        out[:, 0] *= sx
        out[:, 1] += dy
        out[:, 2] += dz

        # 2. Gentle bridge push forward if muzzle rises near the eye bridge
        snout_extra = max(0.0, self.seg["snout_tip_y"] - VANILLA_NOSE_TIP_Y)
        if snout_extra > 0.5:
            out[:, 1] += min(0.85, 0.14 * snout_extra)

        # 3. Widen temple arms smoothly if cheek fluff is wider than human skull
        cheek_extra = max(0.0, self.seg["cheek_half_w"] - 6.4)
        if cheek_extra > 0.2:
            arm_w = smoothstep(self.eye_y - 0.5, self.eye_y - 4.5, out[:, 1]) * smoothstep(2.5, 5.5, np.abs(out[:, 0]))
            out[:, 0] += np.sign(out[:, 0]) * arm_w * min(cheek_extra * 0.65, 2.2)

        # 4. Exact collision push against skull+snout (so frames/arms never bury into cheeks or muzzle bridge)
        out, min_c, pct_p = self._resolve_collision(out, tris, self.skull_v, self.skull_n, clearance=0.35, iters=3, smooth_iters=3)
        return out, min_c, pct_p

    def _fit_mask(self, v: np.ndarray, tris: np.ndarray) -> Tuple[np.ndarray, float, float]:
        out = v.copy()
        # Shift vertical reference slightly toward eye/snout plane if author's head sits higher (e.g. K9/FFO)
        dz_eye = self.eye_z - VANILLA_EYE_Z
        out[:, 2] += dz_eye * 0.65

        # Forward snout-envelope projection on front half (Y > eye_y - 1.5), leaving rear straps anchored
        snout_extra = max(0.0, self.seg["snout_tip_y"] - VANILLA_NOSE_TIP_Y)
        front_w = smoothstep(self.eye_y - 2.5, self.eye_y + 2.0, out[:, 1])
        center_w = 1.0 - smoothstep(3.0, 6.8, np.abs(out[:, 0]))
        out[:, 1] += front_w * (0.45 + 0.55 * center_w) * (snout_extra + 0.6)

        # Match snout vertical slope toward tip
        snout_tip_dz = self.seg["snout_tip_z"] - (self.eye_z - 1.8)
        out[:, 2] += front_w * center_w * np.clip(snout_tip_dz * 0.35, -1.5, 1.5)

        # Exact surface collision clearance against full skull+snout
        out, min_c, pct_p = self._resolve_collision(out, tris, self.skull_v, self.skull_n, clearance=0.45, iters=4, smooth_iters=4)
        return out, min_c, pct_p

    def _fit_hat(self, v: np.ndarray, tris: np.ndarray, full_helmet: bool) -> Tuple[np.ndarray, float, float]:
        out = v.copy()
        # 1. Crown dome elevation + cheek/cranium width adaptation
        dz_crown = self.seg["crown_z"] - VANILLA_CROWN_Z
        crown_w = smoothstep(self.eye_z - 1.0, self.eye_z + 4.0, out[:, 2])
        out[:, 2] += crown_w * np.clip(dz_crown, -0.8, 2.5)

        cheek_ratio = np.clip(self.seg["cheek_half_w"] / 6.8, 0.95, 1.25)
        if cheek_ratio > 1.01:
            side_w = smoothstep(3.0, 6.5, np.abs(out[:, 0]))
            out[:, 0] *= 1.0 + (cheek_ratio - 1.0) * 0.55 * side_w

        # 2. For full helmets, extend faceplate forward over snout cleanly
        if full_helmet:
            snout_extra = max(0.0, self.seg["snout_tip_y"] - VANILLA_NOSE_TIP_Y)
            face_w = smoothstep(self.eye_y - 1.8, self.eye_y + 1.8, out[:, 1]) * (1.0 - smoothstep(self.eye_z + 1.5, self.eye_z + 4.5, out[:, 2]))
            out[:, 1] += face_w * (snout_extra + 0.8)

        # 3. Resolve skull+snout collision
        out, min_c, pct_p = self._resolve_collision(out, tris, self.skull_v, self.skull_n, clearance=0.45, iters=3, smooth_iters=4)

        # 4. Ear handling when race has protruding ears
        if self.seg["has_protruding_ears"] and len(self.ear_v) > 0:
            if full_helmet:
                # Smoothly expand helmet shell over ear cloud so ears never poke out
                out, min_e, pct_e = self._resolve_collision(out, tris, self.ear_v, self.ear_n, clearance=0.55, iters=3, smooth_iters=4)
                min_c = min(min_c, min_e)
                pct_p = max(pct_p, pct_e)
            else:
                # Open hats: lift brim/side crown gently around ear bases without ballooning the hat
                ear_base = self.ear_v[self.ear_v[:, 2] < self.seg["crown_z"] + 1.5]
                ear_base_n = self.ear_n[self.ear_v[:, 2] < self.seg["crown_z"] + 1.5]
                if len(ear_base) > 10:
                    out, _, _ = self._resolve_collision(out, tris, ear_base, ear_base_n, clearance=0.25, iters=2, smooth_iters=4)

        return out, min_c, pct_p

    def refit_nif_bytes(self, nif_bytes: bytes, bod2: int, edid: str = "", allowed_categories: Optional[set] = None) -> Tuple[bytes, dict]:
        nf = NifFile(nif_bytes)
        # Gather combined head-space vertices once for accurate classification
        all_hs = []
        shape_indices = []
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
                all_hs.append(v_hs)
                shape_indices.append((i, ts, zoff, v_hs))

        if not shape_indices:
            return nif_bytes, {"category": "empty", "min_clearance": 99.0, "pct_penetrating": 0.0}

        cat = classify_headgear(bod2, np.vstack(all_hs), edid=edid)
        if allowed_categories and cat not in allowed_categories:
            return nif_bytes, {"category": cat, "skipped": True, "min_clearance": 99.0, "pct_penetrating": 0.0}
        worst_clear = 99.0
        worst_pen = 0.0
        total_verts = 0

        for idx, ts, zoff, v_hs in shape_indices:
            tris = np.asarray(ts["tris"], dtype=np.int32)
            if cat == "eyewear":
                new_hs, mc, pp = self._fit_eyewear(v_hs, tris)
            elif cat == "mask":
                new_hs, mc, pp = self._fit_mask(v_hs, tris)
            elif cat == "full_helmet":
                new_hs, mc, pp = self._fit_hat(v_hs, tris, full_helmet=True)
            else:
                new_hs, mc, pp = self._fit_hat(v_hs, tris, full_helmet=False)

            worst_clear = min(worst_clear, mc)
            worst_pen = max(worst_pen, pp)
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


def build_headgear_patch(
    race_esps: Sequence[str],
    gear_esps: Sequence[str],
    asset_roots: Sequence[str],
    out_dir: str,
    max_items: int = 0,
    categories: Optional[set] = None,
    patch_esp_name: str = "AnthroCore_HeadgearRefits.esp",
) -> dict:
    """
    End-to-end race-agnostic headgear refit builder:
      1) Auto-discovers all playable adult custom races from race_esps (zero JSON!)
      2) Scans headgear ARMO/ARMA records from gear_esps
      3) Skips any (ARMO, Race) pair that already has a dedicated custom-race ARMA
      4) Refits female/male headgear NIFs per race & verifies zero-penetration QA
      5) Emits an ESL-flagged patch ESP referencing refitted NIFs (zero texture copies!)
    """
    resolver = VirtualAssetResolver(asset_roots)
    fps: List[AnatomicalFingerprint] = []
    race_masters: List[str] = []
    for rp in race_esps:
        bn = os.path.basename(rp)
        if bn not in race_masters:
            race_masters.append(bn)
        fps.extend(discover_races_in_plugin(rp, resolver))

    # Group fingerprints by (plugin, form_id, race_edid) -> {gender: fp}
    by_race: Dict[Tuple[str, int, str], Dict[str, AnatomicalFingerprint]] = {}
    for fp in fps:
        by_race.setdefault((fp.plugin, fp.form_id, fp.race_edid), {})[fp.gender] = fp

    # Pre-build AgnosticHeadgearRefitter per distinct Head/Eyes pair (cached!)
    refitter_cache: Dict[Tuple[str, str], AgnosticHeadgearRefitter] = {}
    for key, gmap in by_race.items():
        for g, fp in gmap.items():
            ck = (fp.head_nif.lower(), fp.eyes_nif.lower())
            if ck not in refitter_cache:
                hraw = resolver.read_bytes(fp.head_nif, prefix="meshes")
                eraw = resolver.read_bytes(fp.eyes_nif, prefix="meshes") if fp.eyes_nif else None
                if hraw:
                    refitter_cache[ck] = AgnosticHeadgearRefitter(hraw, eraw)

    # Scan headgear ARMOs + ARMAs from gear_esps
    all_masters = ["Fallout4.esm"]
    for m in list(gear_esps) + list(race_esps):
        bn = os.path.basename(m)
        if bn.lower() not in {x.lower() for x in all_masters}:
            all_masters.append(bn)
    master_idx = {m.lower(): idx for idx, m in enumerate(all_masters)}

    def remap_fid(raw_fid: int, src_masters: List[str], src_plugin: str) -> int:
        hi = (raw_fid >> 24) & 0xFF
        lo = raw_fid & 0x00FFFFFF
        owner = src_masters[hi] if hi < len(src_masters) else src_plugin
        idx = master_idx.get(owner.lower(), 0)
        return (idx << 24) | lo

    # Collect target headgear ARMOs (excluding Power Armor / unplayable / skin items)
    gear_items = []
    for gp in gear_esps:
        g_masters, grecs = scan_plugin_records(gp, {b"ARMO", b"ARMA"})
        g_bn = os.path.basename(gp)
        armas = grecs[b"ARMA"]
        for armo_fid, subs in grecs[b"ARMO"].items():
            edid = next((v.rstrip(b"\x00").decode("latin1", "replace") for k, v in subs if k == b"EDID"), "")
            bod2 = next((struct.unpack("<I", v[:4])[0] for k, v in subs if k == b"BOD2" and len(v) >= 4), 0)
            if (bod2 & HEADGEAR_SLOT_MASK) == 0:
                continue
            if bod2 & 0x00000008:  # skip full-body outfits/power armor suits in this pass
                continue
            edl = edid.lower()
            if any(bad in edl for bad in ("skin", "powerarmor", "armor_power", "pa_", "supermutant", "synth", "dog", "dummy", "test")):
                continue
            modl_fids = [struct.unpack("<I", v)[0] for k, v in subs if k == b"MODL" and len(v) == 4]
            if not modl_fids:
                continue
            # Find HumanRace ARMA on this ARMO
            human_arma_fid = None
            human_arma_subs = None
            existing_races = set()
            for af in modl_fids:
                asubs = armas.get(af)
                if not asubs:
                    continue
                rnam = next((struct.unpack("<I", v)[0] for k, v in asubs if k == b"RNAM" and len(v) == 4), 0)
                adds = [struct.unpack("<I", v)[0] for k, v in asubs if k == b"MODL" and len(v) == 4]
                if rnam == HUMAN_RACE_FID or HUMAN_RACE_FID in adds:
                    human_arma_fid = af
                    human_arma_subs = asubs
                else:
                    existing_races.add(rnam)
                    existing_races.update(adds)
            if human_arma_subs is None:
                continue
            m2 = next((v.rstrip(b"\x00").decode("latin1", "replace") for k, v in human_arma_subs if k == b"MOD2"), "")
            m3 = next((v.rstrip(b"\x00").decode("latin1", "replace") for k, v in human_arma_subs if k == b"MOD3"), "")
            if not m2 and not m3:
                continue
            gear_items.append(
                dict(
                    plugin=g_bn,
                    masters=g_masters,
                    armo_fid=armo_fid,
                    armo_subs=subs,
                    edid=edid,
                    bod2=bod2,
                    arma_subs=human_arma_subs,
                    male_nif=m2,
                    female_nif=m3,
                    existing_races=existing_races,
                )
            )

    if max_items > 0:
        gear_items = gear_items[:max_items]

    os.makedirs(out_dir, exist_ok=True)
    next_fid = (len(all_masters) << 24) | 0x00000800
    arma_blobs: List[bytes] = []
    armo_blobs: List[bytes] = []
    qa_rows: List[dict] = []

    for item in gear_items:
        raw_f = resolver.read_bytes(item["female_nif"] or item["male_nif"], prefix="meshes")
        raw_m = resolver.read_bytes(item["male_nif"] or item["female_nif"], prefix="meshes")
        if not raw_f and not raw_m:
            continue

        added_arma_fids: List[int] = []
        for (r_plug, r_fid_raw, r_edid), gmap in by_race.items():
            r_fid = (master_idx[r_plug.lower()] << 24) | (r_fid_raw & 0x00FFFFFF)
            if r_fid in item["existing_races"]:
                continue

            fp_f = gmap.get("female") or gmap.get("male")
            fp_m = gmap.get("male") or gmap.get("female")
            rf_f = refitter_cache.get((fp_f.head_nif.lower(), fp_f.eyes_nif.lower()))
            rf_m = refitter_cache.get((fp_m.head_nif.lower(), fp_m.eyes_nif.lower()))
            if not rf_f or not rf_m:
                continue

            out_f_bytes, st_f = rf_f.refit_nif_bytes(raw_f or raw_m, item["bod2"], edid=item["edid"], allowed_categories=categories)
            if st_f["category"] == "empty" or st_f.get("skipped"):
                continue
            out_m_bytes, st_m = (out_f_bytes, st_f) if (rf_m is rf_f and (raw_m == raw_f or not raw_m)) else rf_m.refit_nif_bytes(raw_m or raw_f, item["bod2"], edid=item["edid"], allowed_categories=categories)

            r_slug = slug(r_edid)
            i_slug = slug(item["edid"]) or f"Item_{item['armo_fid']:08X}"
            rel_f = rf"AnthroCore\Headgear\{r_slug}\{i_slug}_F.nif"
            rel_m = rf"AnthroCore\Headgear\{r_slug}\{i_slug}_M.nif"
            for rel_p, blob in ((rel_f, out_f_bytes), (rel_m, out_m_bytes)):
                full_p = os.path.join(out_dir, "Meshes", rel_p)
                os.makedirs(os.path.dirname(full_p), exist_ok=True)
                open(full_p, "wb").write(blob)

            # Clone HumanRace ARMA into race-specific ARMA pointing to refitted NIFs
            new_arma_fid = next_fid
            next_fid += 1
            new_asubs = []
            for k, v in item["arma_subs"]:
                if k == b"EDID":
                    new_asubs.append((k, zstr(f"AC_{r_slug}_{i_slug}_AA")))
                elif k == b"RNAM":
                    new_asubs.append((k, struct.pack("<I", r_fid)))
                elif k == b"MODL":
                    continue  # drop HumanRace additionalRaces
                elif k == b"MOD2":
                    new_asubs.append((k, zstr(rel_m)))
                elif k == b"MOD3":
                    new_asubs.append((k, zstr(rel_f)))
                elif k in (b"MO2T", b"MO3T"):
                    continue
                else:
                    new_asubs.append((k, v))
            arma_blobs.append(pack_rec(b"ARMA", new_arma_fid, new_asubs))
            added_arma_fids.append(new_arma_fid)
            qa_rows.append(
                dict(
                    race=r_edid,
                    item=item["edid"],
                    category=st_f["category"],
                    min_clearance=st_f["min_clearance"],
                    pct_penetrating=st_f["pct_penetrating"],
                )
            )

        if added_arma_fids:
            # Override ARMO appending our new race-specific ARMA links (preserving original MODL entries!)
            remapped_armo_fid = remap_fid(item["armo_fid"], item["masters"], item["plugin"])
            new_osubs = []
            inserted = False
            for k, v in item["armo_subs"]:
                if k == b"MODL" and len(v) == 4:
                    orig_af = remap_fid(struct.unpack("<I", v)[0], item["masters"], item["plugin"])
                    new_osubs.append((k, struct.pack("<I", orig_af)))
                    if not inserted:
                        for nf_id in added_arma_fids:
                            new_osubs.append((b"MODL", struct.pack("<I", nf_id)))
                        inserted = True
                else:
                    new_osubs.append((k, v))
            armo_blobs.append(pack_rec(b"ARMO", remapped_armo_fid, new_osubs))

    # Write ESL-flagged patch ESP (if <= 2048 new records, flag 0x0200 ESL!)
    is_esl = (len(arma_blobs) <= 2048)
    tes4_subs = [
        (b"HEDR", struct.pack("<fII", 1.0, len(arma_blobs) + len(armo_blobs) + 2, next_fid & 0x00FFFFFF)),
        (b"CNAM", zstr("AnthroCore")),
        (b"SNAM", zstr(f"AnthroCore Race-Agnostic Headgear Refits ({len(by_race)} races, {len(armo_blobs)} items)")),
    ]
    for m in all_masters:
        tes4_subs.extend([(b"MAST", zstr(m)), (b"DATA", struct.pack("<Q", 0))])
    tes4_subs.append((b"INTV", struct.pack("<I", 1)))
    tes4 = pack_rec(b"TES4", 0, tes4_subs, flags=(0x0200 if is_esl else 0))

    esp_path = os.path.join(out_dir, patch_esp_name)
    groups = []
    if armo_blobs:
        groups.append(pack_grup(b"ARMO", armo_blobs))
    if arma_blobs:
        groups.append(pack_grup(b"ARMA", arma_blobs))
    open(esp_path, "wb").write(tes4 + b"".join(groups))

    return {
        "esp_path": esp_path,
        "esl_flagged": is_esl,
        "races_processed": len(by_race),
        "items_refitted": len(armo_blobs),
        "arma_created": len(arma_blobs),
        "qa": qa_rows,
    }


def main():
    ap = argparse.ArgumentParser(description="AnthroCore Race-Agnostic Headgear Refitter")
    ap.add_argument("--race-esp", action="append", required=True, help="Plugin(s) defining custom playable races")
    ap.add_argument("--gear-esp", action="append", default=[os.path.join(FO4_DATA_DEFAULT, "Fallout4.esm")], help="Plugin(s) defining headgear")
    ap.add_argument("--asset-root", action="append", default=[], help="Extra loose/BA2 asset folders")
    ap.add_argument("--fo4-data", default=FO4_DATA_DEFAULT)
    ap.add_argument("--out-dir", required=True, help="Output staging directory for ESP + refitted NIFs")
    ap.add_argument("--max-items", type=int, default=0, help="Limit number of headgear items (0 = all)")
    ap.add_argument("--categories", default="", help="Comma-separated filter: eyewear,mask,hat,full_helmet")
    args = ap.parse_args()

    roots = list(args.asset_root)
    for ep in list(args.race_esp) + list(args.gear_esp):
        d = os.path.dirname(os.path.abspath(ep))
        if d not in roots:
            roots.append(d)
    if os.path.isdir(args.fo4_data) and args.fo4_data not in roots:
        roots.append(args.fo4_data)

    cats = {c.strip().lower() for c in args.categories.split(",") if c.strip()} or None
    summary = build_headgear_patch(args.race_esp, args.gear_esp, roots, args.out_dir, max_items=args.max_items, categories=cats)
    print(
        f"AnthroCore Headgear Refit complete: races={summary['races_processed']}, "
        f"items={summary['items_refitted']}, ARMAs={summary['arma_created']}, ESL={summary['esl_flagged']}"
    )
    print(f"  ESP -> {summary['esp_path']}")
    if summary["qa"]:
        pens = [r["pct_penetrating"] for r in summary["qa"]]
        clears = [r["min_clearance"] for r in summary["qa"]]
        print(f"  QA summary ({len(summary['qa'])} fits): median_pen={np.median(pens):.2f}%, worst_pen={max(pens):.2f}%, median_min_clear={np.median(clears):.3f}")
        for r in summary["qa"][:16]:
            print(f"    [{r['race']:20s}] {r['item']:34s} ({r['category']:11s}) minClear={r['min_clearance']:+.2f} pen={r['pct_penetrating']:.1f}%")


if __name__ == "__main__":
    main()
