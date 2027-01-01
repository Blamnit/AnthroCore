#!/usr/bin/env python3
"""
AnthroCore — Zero-Config, Race-Agnostic Fallout 4 Anatomy Extractor.

Automatically discovers every non-vanilla playable adult humanoid custom race
across any Fallout 4 plugin / MO2 load order and extracts its exact anatomical
fingerprint directly from the race's own ESP record, Head.nif, Eyes.nif,
Mouth.nif, SkinNaked tail ARMA(s), and Head.tri — requiring ZERO per-race JSON.

Works identically on loose files and BA2-packed assets.

Coordinate convention (FO4 Head-relative space):
  -X = Character Left, +X = Character Right
  +Y = Forward (snout tip), -Y = Back of skull
  +Z = Up (crown / ears)
"""
from __future__ import annotations

import argparse
import json
import os
import struct
import sys
import zlib
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

# Local self-contained NIF parsers inside AnthroCore/tools
_TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)
from nif_tool import NifFile  # noqa: E402
from fo4_nif_mesh import parse_trishape, parse_skin_instance, parse_bone_data  # noqa: E402

FO4_DATA_DEFAULT = os.environ.get(
    "FO4_DATA_DIR",
    r"C:\Program Files (x86)\Steam\steamapps\common\Fallout 4\Data",
)
if not os.path.isdir(FO4_DATA_DEFAULT):
    for _cand in (
        r"C:\SteamLibrary\steamapps\common\Fallout 4\Data",
        r"D:\SteamLibrary\steamapps\common\Fallout 4\Data",
        r"E:\SteamLibrary\steamapps\common\Fallout 4\Data",
    ):
        if os.path.isdir(_cand):
            FO4_DATA_DEFAULT = _cand
            break

# Vanilla human eye / skull reference baselines (BaseFemaleHead.nif + FemaleEyes.nif)
VANILLA_EYE_X = 2.95
VANILLA_EYE_Y = 6.75
VANILLA_EYE_Z = 3.25
VANILLA_CROWN_Z = 10.65
VANILLA_NOSE_TIP_Y = 9.05
VANILLA_HEAD_Z_WORLD = 120.84

# Standard body/hands/feet biped slot mask (Slots 33 Body, 34-35 Hands, 36-38 Arms/Legs, 52-53 Pipboy/FX)
STANDARD_BODY_SLOTS = 0x00000008 | 0x00000010 | 0x00000020 | 0x00400000 | 0x00800000

# Vanilla non-anthro head mesh basenames to exclude
VANILLA_HEAD_STEMS = {
    "basefemalehead",
    "basemalehead",
    "ghoulfemalehead",
    "ghoulmalehead",
    "childhead",
    "synthgen1head",
    "synthgen2head",
}

# Race flags (TESRace::RACE_DATA::flags)
RACE_FLAG_PLAYABLE = 0x00000001
RACE_FLAG_CHILD = 0x00000004

EAR_TUCK_TOKENS = ("eartuck", "ear_tuck", "earfold", "ear_fold", "earflat", "hat_ear", "helmet_ear", "tuck")
EAR_PIN_TOKENS = ("earpin", "ear_pin", "earback", "ear_back", "earangry", "ear_down")
EAR_PERK_TOKENS = ("earperk", "ear_perk", "earalert", "ear_up", "earswivel", "ear_twitch")

# Compiled-in author opt-out mirror (kept in sync with f4se_plugin/src/AuthorOptOut.h)
AUTHOR_OPTOUT_PLUGINS: Tuple[str, ...] = ()
AUTHOR_OPTOUT_RACES: Tuple[str, ...] = ()
AUTHOR_OPTOUT_PREFIXES: Tuple[str, ...] = ()


def is_author_opted_out(plugin_name: str, race_edid: str) -> bool:
    pl = plugin_name.lower()
    rl = race_edid.lower()
    if any(pl == p.lower() for p in AUTHOR_OPTOUT_PLUGINS):
        return True
    if any(rl == r.lower() for r in AUTHOR_OPTOUT_RACES):
        return True
    if any(rl.startswith(pfx.lower()) for pfx in AUTHOR_OPTOUT_PREFIXES):
        return True
    return False


class VirtualAssetResolver:
    """Resolves Fallout 4 virtual Data-relative paths across loose mod folders and BA2 archives."""

    def __init__(self, search_roots: Sequence[str]):
        self.roots: List[str] = [os.path.abspath(r) for r in search_roots if os.path.isdir(r)]
        self._ba2_indices: Dict[str, Dict[str, Tuple[int, int, int]]] = {}
        self._ba2_paths: List[str] = []
        self._discover_ba2s()

    def _discover_ba2s(self):
        seen = set()
        for root in self.roots:
            try:
                for fn in sorted(os.listdir(root)):
                    fl = fn.lower()
                    if fl.endswith(".ba2") and "textures" not in fl:
                        full = os.path.join(root, fn)
                        if full.lower() not in seen:
                            seen.add(full.lower())
                            self._ba2_paths.append(full)
            except OSError:
                pass

    def _load_ba2_index(self, ba2_path: str) -> Dict[str, Tuple[int, int, int]]:
        if ba2_path in self._ba2_indices:
            return self._ba2_indices[ba2_path]
        idx: Dict[str, Tuple[int, int, int]] = {}
        try:
            with open(ba2_path, "rb") as f:
                if f.read(4) != b"BTDX":
                    self._ba2_indices[ba2_path] = idx
                    return idx
                _ver, kind, num_files, name_off = struct.unpack("<I4sIQ", f.read(20))
                if kind != b"GNRL":
                    self._ba2_indices[ba2_path] = idx
                    return idx
                ents = [struct.unpack("<I4sIIQIII", f.read(36)) for _ in range(num_files)]
                f.seek(name_off)
                for e in ents:
                    ln = struct.unpack("<H", f.read(2))[0]
                    nm = f.read(ln).decode("utf-8", errors="replace").lower().replace("/", "\\")
                    idx[nm] = (e[4], e[5], e[6])
        except OSError:
            pass
        self._ba2_indices[ba2_path] = idx
        return idx

    def read_bytes(self, rel_path: str, prefix: str = "meshes") -> Optional[bytes]:
        if not rel_path:
            return None
        norm = rel_path.strip().replace("/", "\\").lstrip("\\")
        if prefix and not norm.lower().startswith(prefix.lower() + "\\"):
            norm = f"{prefix}\\{norm}"
        norm_l = norm.lower()

        # 1) Loose files first (mod priority order: earlier roots win)
        for root in self.roots:
            cand = os.path.join(root, norm)
            if os.path.isfile(cand):
                with open(cand, "rb") as f:
                    return f.read()

        # 2) Fallback to GNRL BA2 archives
        for ba2 in self._ba2_paths:
            idx = self._load_ba2_index(ba2)
            ent = idx.get(norm_l)
            if ent is not None:
                off, psz, usz = ent
                with open(ba2, "rb") as f:
                    f.seek(off)
                    raw = f.read(psz if psz > 0 else usz)
                    return zlib.decompress(raw) if psz > 0 else raw
        return None


def parse_subrecords(body: bytes) -> List[Tuple[bytes, bytes]]:
    subs: List[Tuple[bytes, bytes]] = []
    p, n, big_sz = 0, len(body), None
    while p + 6 <= n:
        sig = body[p:p + 4]
        sz = struct.unpack_from("<H", body, p + 4)[0]
        p += 6
        if sig == b"XXXX":
            big_sz = struct.unpack_from("<I", body, p)[0]
            p += sz
            continue
        if big_sz is not None:
            sz = big_sz
            big_sz = None
        subs.append((sig, body[p:p + sz]))
        p += sz
    return subs


def scan_plugin_records(esp_path: str, wanted_sigs: set) -> Tuple[List[str], Dict[bytes, Dict[int, List[Tuple[bytes, bytes]]]]]:
    """Parse master list and requested top-level record types from an ESP/ESM/ESL."""
    raw = open(esp_path, "rb").read()
    tes4_sz = struct.unpack_from("<I", raw, 4)[0]
    tes4_subs = parse_subrecords(raw[24:24 + tes4_sz])
    masters = [v.rstrip(b"\x00").decode("latin1", errors="replace") for k, v in tes4_subs if k == b"MAST"]

    out: Dict[bytes, Dict[int, List[Tuple[bytes, bytes]]]] = {s: {} for s in wanted_sigs}

    def scan(pos: int, end: int):
        while pos + 24 <= end:
            sig = raw[pos:pos + 4]
            sz = struct.unpack_from("<I", raw, pos + 4)[0]
            if sig == b"GRUP":
                glabel = raw[pos + 8:pos + 12]
                gtype = struct.unpack_from("<I", raw, pos + 12)[0]
                if gtype != 0 or glabel in wanted_sigs:
                    scan(pos + 24, pos + sz)
                pos += sz
            else:
                if sig in wanted_sigs:
                    fl, fid = struct.unpack_from("<II", raw, pos + 8)
                    body = raw[pos + 24:pos + 24 + sz]
                    if fl & 0x00040000:
                        body = zlib.decompress(body[4:])
                    out[sig][fid] = parse_subrecords(body)
                pos += 24 + sz

    scan(24 + tes4_sz, len(raw))
    return masters, out


def extract_nif_vertices_headspace(nif_bytes: bytes) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Parse all BSTriShape/BSSubIndexTriShape geometry from a NIF and normalize
    into standard FO4 Head-relative coordinates (Z~0 at head pivot).
    Returns (verts [N,3], normals [N,3], tris [T,3]).
    """
    nf = NifFile(nif_bytes)
    all_v, all_n, all_t = [], [], []
    v_offset = 0
    z_shift = 0.0

    for i in range(nf.num_blocks):
        if nf.block_type(i) not in ("BSTriShape", "BSSubIndexTriShape"):
            continue
        ts = parse_trishape(nf, i)
        if ts["num_verts"] == 0:
            continue
        v = np.asarray(ts["verts"], dtype=np.float32)
        n = np.asarray(ts["normals"], dtype=np.float32)
        t = np.asarray(ts["tris"], dtype=np.int32)

        # Detect World-Space Z~120.84 vs Head-Relative Z~0.0 via HEAD bone or vertex Z
        local_z_shift = 0.0
        if ts["skin"] >= 0:
            sk = parse_skin_instance(nf, ts["skin"])
            bd = parse_bone_data(nf, sk["bone_data_idx"])
            for bn in ("HEAD", "Head_skin"):
                if bn in sk["bone_names"]:
                    bi = sk["bone_names"].index(bn)
                    R = np.array(bd[bi]["rot"], dtype=np.float32).reshape(3, 3)
                    tr = np.array(bd[bi]["trans"], dtype=np.float32)
                    sc = float(bd[bi]["scale"])
                    wpos = -R.T @ tr / max(sc, 1e-6)
                    if wpos[2] > 60.0:
                        local_z_shift = float(wpos[2])
                    break
        if local_z_shift == 0.0 and float(np.percentile(v[:, 2], 50)) > 60.0:
            local_z_shift = VANILLA_HEAD_Z_WORLD

        if local_z_shift > 0.0:
            v = v.copy()
            v[:, 2] -= local_z_shift
            z_shift = local_z_shift

        all_v.append(v)
        all_n.append(n)
        if len(t):
            all_t.append(t + v_offset)
        v_offset += len(v)

    if not all_v:
        return (
            np.zeros((0, 3), dtype=np.float32),
            np.zeros((0, 3), dtype=np.float32),
            np.zeros((0, 3), dtype=np.int32),
        )
    verts = np.vstack(all_v)
    norms = np.vstack(all_n)
    norms /= np.maximum(np.linalg.norm(norms, axis=1, keepdims=True), 1e-6)
    tris = np.vstack(all_t) if all_t else np.zeros((0, 3), dtype=np.int32)
    return verts, norms, tris


def scan_tri_morph_names(tri_bytes: bytes) -> List[str]:
    """Read morph names from a Fallout 4 FRTRI003 binary without loading full deltas into memory."""
    if not tri_bytes or len(tri_bytes) < 64 or tri_bytes[:8] != b"FRTRI003":
        return []
    num_v, num_tris, num_quads, _u1, _u2, num_uvs, _flags, num_morphs = struct.unpack_from("<8I", tri_bytes, 8)
    off = 64 + num_v * 12 + num_tris * 12 + num_quads * 16 + num_uvs * 8 + num_tris * 12 + num_quads * 16
    names: List[str] = []
    n_bytes = len(tri_bytes)
    for _ in range(num_morphs):
        if off + 4 > n_bytes:
            break
        nlen = struct.unpack_from("<I", tri_bytes, off)[0]
        off += 4
        if off + nlen + 4 + num_v * 6 > n_bytes:
            break
        nm = tri_bytes[off:off + nlen].rstrip(b"\x00").decode("latin1", errors="replace")
        off += nlen + 4 + num_v * 6
        names.append(nm)
    return names


def classify_ear_morphs(morph_names: Sequence[str]) -> Dict[str, List[str]]:
    tuck, pin, perk = [], [], []
    for nm in morph_names:
        nl = nm.lower()
        if any(tok in nl for tok in EAR_TUCK_TOKENS):
            tuck.append(nm)
        elif any(tok in nl for tok in EAR_PIN_TOKENS):
            pin.append(nm)
        elif any(tok in nl for tok in EAR_PERK_TOKENS):
            perk.append(nm)
    return {"ear_tuck": tuck, "ear_pin": pin, "ear_perk": perk}


@dataclass
class AnatomicalFingerprint:
    race_edid: str
    plugin: str
    form_id: int
    gender: str  # "female" | "male"
    head_nif: str
    eyes_nif: str
    mouth_nif: str
    head_tri: str
    eye_l: Tuple[float, float, float]
    eye_r: Tuple[float, float, float]
    eye_radius: float
    crown_z: float
    back_y: float
    forehead_y: float
    cheek_half_w: float
    neck_min_z: float
    snout_tip_y: float
    snout_tip_z: float
    snout_length_past_eyes: float
    snout_half_width: float
    has_protruding_ears: bool
    ear_vert_count: int
    ear_l_center: Optional[Tuple[float, float, float]] = None
    ear_r_center: Optional[Tuple[float, float, float]] = None
    ear_max_z: float = 0.0
    ear_max_x: float = 0.0
    tail_slots: List[int] = field(default_factory=list)
    tail_nifs: List[str] = field(default_factory=list)
    tri_morph_count: int = 0
    ear_morphs: Dict[str, List[str]] = field(default_factory=dict)
    head_vert_count: int = 0
    head_tri_count: int = 0

    def to_dict(self) -> dict:
        return {
            "race_edid": self.race_edid,
            "plugin": self.plugin,
            "form_id": f"0x{self.form_id:08X}",
            "gender": self.gender,
            "assets": {
                "head_nif": self.head_nif,
                "eyes_nif": self.eyes_nif,
                "mouth_nif": self.mouth_nif,
                "head_tri": self.head_tri,
                "tail_nifs": self.tail_nifs,
            },
            "eyes": {
                "left": [round(x, 3) for x in self.eye_l],
                "right": [round(x, 3) for x in self.eye_r],
                "radius": round(self.eye_radius, 3),
                "delta_from_vanilla": [
                    round(0.5 * (abs(self.eye_l[0]) + abs(self.eye_r[0])) - VANILLA_EYE_X, 3),
                    round(0.5 * (self.eye_l[1] + self.eye_r[1]) - VANILLA_EYE_Y, 3),
                    round(0.5 * (self.eye_l[2] + self.eye_r[2]) - VANILLA_EYE_Z, 3),
                ],
            },
            "cranium": {
                "crown_z": round(self.crown_z, 3),
                "back_y": round(self.back_y, 3),
                "forehead_y": round(self.forehead_y, 3),
                "cheek_half_w": round(self.cheek_half_w, 3),
                "neck_min_z": round(self.neck_min_z, 3),
                "crown_delta_z": round(self.crown_z - VANILLA_CROWN_Z, 3),
            },
            "snout": {
                "tip_y": round(self.snout_tip_y, 3),
                "tip_z": round(self.snout_tip_z, 3),
                "length_past_eyes": round(self.snout_length_past_eyes, 3),
                "half_width": round(self.snout_half_width, 3),
            },
            "ears": {
                "has_protruding_ears": self.has_protruding_ears,
                "vert_count": self.ear_vert_count,
                "left_center": [round(x, 3) for x in self.ear_l_center] if self.ear_l_center else None,
                "right_center": [round(x, 3) for x in self.ear_r_center] if self.ear_r_center else None,
                "max_z": round(self.ear_max_z, 3),
                "max_x": round(self.ear_max_x, 3),
            },
            "tail": {
                "biped_slots": self.tail_slots,
            },
            "morphs": {
                "total": self.tri_morph_count,
                **self.ear_morphs,
            },
            "mesh_stats": {
                "head_verts": self.head_vert_count,
                "head_tris": self.head_tri_count,
            },
        }


def segment_head_anatomy(
    head_v: np.ndarray,
    eyes_v: Optional[np.ndarray] = None,
) -> dict:
    """
    Pure geometry-driven segmentation of ANY FO4 humanoid/anthro head NIF into:
      - Eye centers (from Eyes.nif when available, fallback to orbital estimation)
      - Cranium dome (crown_z, back_y, forehead_y, cheek_half_w)
      - Snout envelope (snout_tip_y, snout_tip_z, length_past_eyes, half_width)
      - Bilateral protruding ear vertex mask (is_ear) via cranial-ellipsoid subtraction
    """
    # 1. Exact Eye Centers from Eyes.nif (FO4: L = -X, R = +X)
    if eyes_v is not None and len(eyes_v) >= 8:
        el = eyes_v[eyes_v[:, 0] < 0.0]
        er = eyes_v[eyes_v[:, 0] > 0.0]
        if len(el) >= 4 and len(er) >= 4:
            eye_l = tuple(float(x) for x in el.mean(axis=0))
            eye_r = tuple(float(x) for x in er.mean(axis=0))
            r_l = float(np.median(np.linalg.norm(el - np.array(eye_l), axis=1)))
            r_r = float(np.median(np.linalg.norm(er - np.array(eye_r), axis=1)))
            eye_rad = 0.5 * (r_l + r_r)
        else:
            eye_l = (-VANILLA_EYE_X, VANILLA_EYE_Y, VANILLA_EYE_Z)
            eye_r = (VANILLA_EYE_X, VANILLA_EYE_Y, VANILLA_EYE_Z)
            eye_rad = 1.15
    else:
        eye_l = (-VANILLA_EYE_X, VANILLA_EYE_Y, VANILLA_EYE_Z)
        eye_r = (VANILLA_EYE_X, VANILLA_EYE_Y, VANILLA_EYE_Z)
        eye_rad = 1.15

    eye_y = 0.5 * (eye_l[1] + eye_r[1])
    eye_z = 0.5 * (eye_l[2] + eye_r[2])
    eye_abs_x = 0.5 * (abs(eye_l[0]) + abs(eye_r[0]))

    # 2. Midline cranium dome (strictly along sagittal midline |X|<0.95 so close-set tall
    #    bunny/jackal ears never pollute crown_z!)
    crown_m = (np.abs(head_v[:, 0]) < 0.95) & (head_v[:, 1] > -4.5) & (head_v[:, 1] < 4.0) & (head_v[:, 2] > eye_z)
    if int(np.sum(crown_m)) < 6:
        crown_m = (np.abs(head_v[:, 0]) < 1.8) & (head_v[:, 1] > -5.0) & (head_v[:, 1] < 4.5) & (head_v[:, 2] > eye_z)
    crown_z = float(np.percentile(head_v[crown_m, 2], 95)) if np.any(crown_m) else float(np.percentile(head_v[:, 2], 95))

    back_m = (np.abs(head_v[:, 0]) < 3.0) & (head_v[:, 2] > 0.0) & (head_v[:, 2] < crown_z)
    back_y = float(np.percentile(head_v[back_m, 1], 1)) if np.any(back_m) else float(head_v[:, 1].min())

    fore_m = (np.abs(head_v[:, 0]) < 2.0) & (head_v[:, 2] >= eye_z + 2.2) & (head_v[:, 2] < crown_z - 0.5) & (head_v[:, 1] > 0.0)
    forehead_y = float(np.percentile(head_v[fore_m, 1], 95)) if np.any(fore_m) else eye_y - 0.5

    neck_min_z = float(head_v[:, 2].min())

    # 3. Snout envelope (protrusion forward of the eyes, below brow, centered around X=0)
    snout_m = (head_v[:, 1] > eye_y + 0.6) & (head_v[:, 2] < eye_z + 1.2) & (head_v[:, 2] > eye_z - 6.5) & (np.abs(head_v[:, 0]) < max(eye_abs_x * 1.4, 4.5))
    if np.any(snout_m):
        sv = head_v[snout_m]
        snout_tip_y = float(np.percentile(sv[:, 1], 99.5))
        tip_band = sv[sv[:, 1] >= snout_tip_y - 0.7]
        snout_tip_z = float(np.median(tip_band[:, 2])) if len(tip_band) else eye_z - 1.5
        mid_y = 0.5 * (eye_y + snout_tip_y)
        mid_band = sv[(sv[:, 1] >= mid_y - 0.8) & (sv[:, 1] <= mid_y + 0.8)]
        snout_half_w = float(np.percentile(np.abs(mid_band[:, 0]), 95)) if len(mid_band) else 2.0
    else:
        snout_tip_y = float(head_v[:, 1].max())
        snout_tip_z = eye_z - 1.5
        snout_half_w = 2.0
    snout_len = max(0.0, snout_tip_y - eye_y)

    # 4. Cranial-ellipsoid subtraction for bilateral protruding ears (upright AND side-drooping!)
    cy = 0.5 * (back_y + min(forehead_y, eye_y - 0.2))
    ry = max(0.5 * (min(forehead_y, eye_y - 0.2) - back_y) + 0.9, 6.2)
    cz = 0.5 * (eye_z - 1.0 + crown_z)
    rz = max(0.5 * (crown_z - (eye_z - 1.0)) + 0.35, 5.2)
    # Estimate cranial temple half-width just above eyes (excludes cheek fluff & protruding ears)
    temple_m = (head_v[:, 1] > back_y + 1.5) & (head_v[:, 1] < eye_y - 1.0) & (head_v[:, 2] > eye_z + 0.5) & (head_v[:, 2] < crown_z - 1.0)
    rx = float(np.percentile(np.abs(head_v[temple_m, 0]), 70)) + 0.45 if np.any(temple_m) else 5.6
    rx = float(np.clip(rx, 4.8, 6.2))

    ellip_d2 = ((head_v[:, 0] / rx) ** 2) + (((head_v[:, 1] - cy) / ry) ** 2) + (((head_v[:, 2] - cz) / rz) ** 2)
    # Detect:
    #  (a) standard upright/angled ears above eye_z + 1.2 outside cranial ellipsoid
    #  (b) tall top-set ears rising above crown_z + 0.45 even near midline (|X| > 0.9)
    #  (c) wide side-set / drooping ears behind the temples (Y < eye_y - 2.2, Z > eye_z - 1.5, |X| > rx + 1.0)
    is_ear = (
        (head_v[:, 1] < eye_y + 0.8)
        & (head_v[:, 1] > back_y - 3.5)
        & (
            ((head_v[:, 2] > eye_z + 1.2) & (np.abs(head_v[:, 0]) > 2.4) & (ellip_d2 > 0.98))
            | ((head_v[:, 2] > crown_z + 0.45) & (np.abs(head_v[:, 0]) > 0.9))
            | ((head_v[:, 2] > eye_z - 1.5) & (head_v[:, 1] < eye_y - 2.2) & (np.abs(head_v[:, 0]) > max(rx + 1.0, 6.8)) & (ellip_d2 > 1.25))
        )
    )

    ear_l_pts = head_v[is_ear & (head_v[:, 0] < 0.0)]
    ear_r_pts = head_v[is_ear & (head_v[:, 0] > 0.0)]
    # Require bilateral presence so stray asymmetric artifacts aren't flagged as ears
    has_ears = (len(ear_l_pts) >= 25) and (len(ear_r_pts) >= 25)
    if has_ears:
        # Also include ear-base transition rings near the ear centers so broad/low-set ears
        # don't leave ear-base bumps in the skull collision mesh.
        el_c = ear_l_pts.mean(axis=0)
        er_c = ear_r_pts.mean(axis=0)
        ear_z_floor = min(eye_z + 2.2, float(min(el_c[2], er_c[2])) - 1.2)
        near_ear_base = (head_v[:, 2] > max(eye_z - 1.8, ear_z_floor)) & (
            (np.linalg.norm(head_v - el_c[None, :], axis=1) < 2.2)
            | (np.linalg.norm(head_v - er_c[None, :], axis=1) < 2.2)
        )
        is_ear = is_ear | near_ear_base
        ear_l_pts = head_v[is_ear & (head_v[:, 0] < 0.0)]
        ear_r_pts = head_v[is_ear & (head_v[:, 0] > 0.0)]
    else:
        is_ear = np.zeros(len(head_v), dtype=bool)
        ear_l_pts = np.zeros((0, 3), dtype=np.float32)
        ear_r_pts = np.zeros((0, 3), dtype=np.float32)

    # Measure cheek_half_w on non-ear skull vertices so side-drooping ears never bloat hat/glasses width!
    side_m = (~is_ear) & (head_v[:, 1] > -2.5) & (head_v[:, 1] < eye_y) & (head_v[:, 2] > eye_z - 5.5) & (head_v[:, 2] < eye_z + 2.2)
    cheek_half_w = float(np.percentile(np.abs(head_v[side_m, 0]), 99)) if np.any(side_m) else float(np.percentile(np.abs(head_v[~is_ear, 0]), 95))

    return {
        "eye_l": eye_l,
        "eye_r": eye_r,
        "eye_radius": eye_rad,
        "crown_z": crown_z,
        "back_y": back_y,
        "forehead_y": forehead_y,
        "cheek_half_w": cheek_half_w,
        "neck_min_z": neck_min_z,
        "snout_tip_y": snout_tip_y,
        "snout_tip_z": snout_tip_z,
        "snout_length_past_eyes": snout_len,
        "snout_half_width": snout_half_w,
        "has_protruding_ears": has_ears,
        "is_ear": is_ear,
        "ear_l_pts": ear_l_pts,
        "ear_r_pts": ear_r_pts,
        "ear_l_center": tuple(float(x) for x in ear_l_pts.mean(axis=0)) if has_ears else None,
        "ear_r_center": tuple(float(x) for x in ear_r_pts.mean(axis=0)) if has_ears else None,
        "ear_max_z": float(head_v[is_ear, 2].max()) if has_ears else crown_z,
        "ear_max_x": float(np.abs(head_v[is_ear, 0]).max()) if has_ears else cheek_half_w,
    }


def discover_races_in_plugin(
    esp_path: str,
    resolver: VirtualAssetResolver,
    include_non_playable: bool = False,
) -> List[AnatomicalFingerprint]:
    """
    Auto-discover all adult custom humanoid/anthro races inside an ESP/ESM
    and extract their AnatomicalFingerprints with zero external config.
    """
    _masters, recs = scan_plugin_records(esp_path, {b"RACE", b"HDPT", b"ARMO", b"ARMA"})
    races_raw = recs[b"RACE"]
    hdpts_raw = recs[b"HDPT"]
    armos_raw = recs[b"ARMO"]
    armas_raw = recs[b"ARMA"]

    # Index HDPT records
    hdpt_info: Dict[int, dict] = {}
    for fid, subs in hdpts_raw.items():
        edid = ""
        modl = ""
        pnam = -1
        data_fl = 0
        tris: Dict[int, str] = {}
        cur_nam0 = None
        for k, v in subs:
            if k == b"EDID":
                edid = v.rstrip(b"\x00").decode("latin1", errors="replace")
            elif k == b"MODL":
                modl = v.rstrip(b"\x00").decode("latin1", errors="replace")
            elif k == b"PNAM" and len(v) == 4:
                pnam = struct.unpack("<I", v)[0]
            elif k == b"DATA" and len(v) >= 1:
                data_fl = v[0]
            elif k == b"NAM0" and len(v) == 4:
                cur_nam0 = struct.unpack("<I", v)[0]
            elif k == b"NAM1" and cur_nam0 is not None:
                tris[cur_nam0] = v.rstrip(b"\x00").decode("latin1", errors="replace")
                cur_nam0 = None
        hdpt_info[fid] = dict(edid=edid, modl=modl, pnam=pnam, data=data_fl, tris=tris)

    # Index ARMO & ARMA for automatic tail-slot discovery
    armo_modls: Dict[int, List[int]] = {}
    for fid, subs in armos_raw.items():
        armo_modls[fid] = [struct.unpack("<I", v)[0] for k, v in subs if k == b"MODL" and len(v) == 4]

    arma_info: Dict[int, dict] = {}
    for fid, subs in armas_raw.items():
        bod2 = 0
        m2, m3 = "", ""
        for k, v in subs:
            if k == b"BOD2" and len(v) >= 4:
                bod2 = struct.unpack("<I", v[:4])[0]
            elif k == b"MOD2":
                m2 = v.rstrip(b"\x00").decode("latin1", errors="replace")
            elif k == b"MOD3":
                m3 = v.rstrip(b"\x00").decode("latin1", errors="replace")
        arma_info[fid] = dict(bod2=bod2, male_nif=m2, female_nif=m3)

    results: List[AnatomicalFingerprint] = []
    plugin_name = os.path.basename(esp_path)

    for rfid, subs in races_raw.items():
        edid = ""
        skels: List[str] = []
        rflags = 0
        wnam = 0
        # RACE splits male and female headparts using MNAM / FNAM markers
        cur_gender = "male"
        g_heads: Dict[str, List[int]] = {"male": [], "female": []}
        for k, v in subs:
            if k == b"EDID":
                edid = v.rstrip(b"\x00").decode("latin1", errors="replace")
            elif k == b"ANAM":
                skels.append(v.rstrip(b"\x00").decode("latin1", errors="replace"))
            elif k == b"DATA" and len(v) >= 36:
                rflags = struct.unpack_from("<I", v, 32)[0]
            elif k == b"WNAM" and len(v) == 4:
                wnam = struct.unpack("<I", v)[0]
            elif k == b"MNAM":
                cur_gender = "male"
            elif k == b"FNAM":
                cur_gender = "female"
            elif k == b"HEAD" and len(v) == 4:
                g_heads[cur_gender].append(struct.unpack("<I", v)[0])

        # Skip child races, author-opted-out races, & non-human-skeleton races
        if (rflags & RACE_FLAG_CHILD) or "child" in edid.lower():
            continue
        if is_author_opted_out(plugin_name, edid):
            continue
        if not include_non_playable and not (rflags & RACE_FLAG_PLAYABLE):
            continue
        if not any("characterassets\\skeleton.nif" in s.lower().replace("/", "\\") for s in skels):
            continue

        # Discover tail slots/NIFs from SkinNaked ARMA list (slot-agnostic!)
        tail_slots: List[int] = []
        tail_nifs_g: Dict[str, List[str]] = {"male": [], "female": []}
        for afid in armo_modls.get(wnam, []):
            ai = arma_info.get(afid)
            if not ai:
                continue
            aux_mask = ai["bod2"] & ~STANDARD_BODY_SLOTS
            if aux_mask != 0:
                for bit in range(32):
                    if aux_mask & (1 << bit):
                        slot_num = 30 + bit
                        if slot_num not in tail_slots:
                            tail_slots.append(slot_num)
                if ai["male_nif"] and "dummy" not in ai["male_nif"].lower():
                    tail_nifs_g["male"].append(ai["male_nif"])
                if ai["female_nif"] and "dummy" not in ai["female_nif"].lower():
                    tail_nifs_g["female"].append(ai["female_nif"])

        # Extract per-gender anatomy (deduplicating if male and female share identical head NIF)
        seen_head_nifs = set()
        for gender in ("female", "male"):
            h_list = g_heads[gender] or g_heads["female"] or g_heads["male"]
            face_hp = next((hdpt_info[h] for h in h_list if h in hdpt_info and hdpt_info[h]["pnam"] == 1), None)
            eyes_hp = next((hdpt_info[h] for h in h_list if h in hdpt_info and hdpt_info[h]["pnam"] == 2), None)
            mouth_hp = next((hdpt_info[h] for h in h_list if h in hdpt_info and hdpt_info[h]["pnam"] == 8), None)
            if not face_hp or not face_hp["modl"]:
                continue
            stem = os.path.splitext(os.path.basename(face_hp["modl"]))[0].lower()
            if stem in VANILLA_HEAD_STEMS:
                continue
            norm_head_key = face_hp["modl"].lower().replace("/", "\\")
            if norm_head_key in seen_head_nifs:
                continue

            head_raw = resolver.read_bytes(face_hp["modl"], prefix="meshes")
            if not head_raw:
                continue
            head_v, _head_n, head_t = extract_nif_vertices_headspace(head_raw)
            if len(head_v) < 50:
                continue
            seen_head_nifs.add(norm_head_key)

            eyes_v = None
            eyes_nif = eyes_hp["modl"] if eyes_hp else ""
            if eyes_nif:
                eraw = resolver.read_bytes(eyes_nif, prefix="meshes")
                if eraw:
                    eyes_v, _, _ = extract_nif_vertices_headspace(eraw)

            mouth_nif = mouth_hp["modl"] if mouth_hp else ""
            head_tri = face_hp["tris"].get(1, "")
            tri_morphs: List[str] = []
            if head_tri:
                traw = resolver.read_bytes(head_tri, prefix="meshes")
                if traw:
                    tri_morphs = scan_tri_morph_names(traw)

            seg = segment_head_anatomy(head_v, eyes_v)
            results.append(
                AnatomicalFingerprint(
                    race_edid=edid,
                    plugin=plugin_name,
                    form_id=rfid,
                    gender=gender,
                    head_nif=face_hp["modl"],
                    eyes_nif=eyes_nif,
                    mouth_nif=mouth_nif,
                    head_tri=head_tri,
                    eye_l=seg["eye_l"],
                    eye_r=seg["eye_r"],
                    eye_radius=seg["eye_radius"],
                    crown_z=seg["crown_z"],
                    back_y=seg["back_y"],
                    forehead_y=seg["forehead_y"],
                    cheek_half_w=seg["cheek_half_w"],
                    neck_min_z=seg["neck_min_z"],
                    snout_tip_y=seg["snout_tip_y"],
                    snout_tip_z=seg["snout_tip_z"],
                    snout_length_past_eyes=seg["snout_length_past_eyes"],
                    snout_half_width=seg["snout_half_width"],
                    has_protruding_ears=seg["has_protruding_ears"],
                    ear_vert_count=int(np.sum(seg["is_ear"])),
                    ear_l_center=seg["ear_l_center"],
                    ear_r_center=seg["ear_r_center"],
                    ear_max_z=seg["ear_max_z"],
                    ear_max_x=seg["ear_max_x"],
                    tail_slots=tail_slots,
                    tail_nifs=tail_nifs_g[gender],
                    tri_morph_count=len(tri_morphs),
                    ear_morphs=classify_ear_morphs(tri_morphs),
                    head_vert_count=len(head_v),
                    head_tri_count=len(head_t),
                )
            )
    return results


def main():
    ap = argparse.ArgumentParser(description="Race-agnostic Fallout 4 anthro anatomy extractor")
    ap.add_argument("--esp", action="append", required=True, help="Path(s) to plugin .esp/.esm files")
    ap.add_argument("--asset-root", action="append", default=[], help="Extra loose/BA2 root folder(s)")
    ap.add_argument("--fo4-data", default=FO4_DATA_DEFAULT, help="Fallout 4 Data directory")
    ap.add_argument("--include-non-playable", action="store_true", help="Also scan non-playable custom races")
    ap.add_argument("--out-json", default="", help="Optional path to dump extracted fingerprints JSON")
    args = ap.parse_args()

    roots = list(args.asset_root)
    for ep in args.esp:
        d = os.path.dirname(os.path.abspath(ep))
        if d not in roots:
            roots.append(d)
    if os.path.isdir(args.fo4_data):
        roots.append(args.fo4_data)

    resolver = VirtualAssetResolver(roots)
    all_fps: List[AnatomicalFingerprint] = []
    for ep in args.esp:
        fps = discover_races_in_plugin(ep, resolver, include_non_playable=args.include_non_playable)
        all_fps.extend(fps)

    print(f"Discovered {len(all_fps)} custom race profiles across {len(args.esp)} plugin(s):\n")
    for fp in all_fps:
        ec = f"({0.5*(abs(fp.eye_l[0])+abs(fp.eye_r[0])):.2f}, {0.5*(fp.eye_l[1]+fp.eye_r[1]):.2f}, {0.5*(fp.eye_l[2]+fp.eye_r[2]):.2f})"
        ear_s = f"YES({fp.ear_vert_count}v, maxZ={fp.ear_max_z:.1f})" if fp.has_protruding_ears else "no"
        em_s = ", ".join(f"{k}:{len(v)}" for k, v in fp.ear_morphs.items() if v) or "none"
        print(
            f"  [{fp.plugin:22s}] {fp.race_edid:22s} ({fp.gender:6s}) "
            f"eye={ec} snout+{fp.snout_length_past_eyes:.2f} (tipY={fp.snout_tip_y:.1f}) "
            f"crownZ={fp.crown_z:.1f} ears={ear_s:18s} tailSlots={fp.tail_slots} tri={fp.tri_morph_count}({em_s})"
        )

    if args.out_json:
        os.makedirs(os.path.dirname(os.path.abspath(args.out_json)), exist_ok=True)
        with open(args.out_json, "w", encoding="utf-8") as f:
            json.dump([fp.to_dict() for fp in all_fps], f, indent=2)
        print(f"\nWrote {args.out_json}")


if __name__ == "__main__":
    main()
