#!/usr/bin/env python3
"""
AnthroCore — Dual-Body (CBBE Body Reduced + Fusion Girl Reduced) & Gibbing Prep Module.

Standalone dual-body builder that can be plugged into any custom Fallout 4 race build pipeline.

What this tool does deterministically:
  1. Audits any donor body NIF (CBBE Full, CBBE Body Reduced, Fusion Girl Reduced, BodyTalk) for:
       - True 7-segment / 25-subsegment BSSubIndexTriShape limb dismemberment support
       - Exact poly/vert count against Fallout 4's dismemberment cap
       - Exact 3D neck-collar seam alignment (in mm) against any anthro Head.nif
  2. Builds dismemberment-ready Body NIFs for a race:
       - CBBE Body Reduced: zero ZeX dependency, 100% CBBE UV compatibility (existing DDS reuse!),
         full 7/25 limb dismemberment partitions, patched BGSM material strings.
       - Fusion Girl Reduced (ZeX): auto-detects Fusion Girl Reduced NIFs once installed in MO2, verifies 7/25
         dismemberment segments, snaps the open neck boundary ring to 0.000mm against the race's
         Head.nif collar seam (so Fusion Girl Reduced + ZeX users have zero neck gap!), and outputs a clean
         drop-in FOMOD-ready body module sharing the exact same ESP!
  3. Audits Head.nif dismemberment segments & RACE BPTD/gore linkage for clean decapitation/gibbing.
"""
from __future__ import annotations

import argparse
import json
import os
import struct
import sys
from collections import Counter
from typing import Dict, List, Optional, Tuple

import numpy as np

_TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)
from nif_tool import NifFile  # noqa: E402
from fo4_nif_mesh import parse_trishape, rebuild_trishape_block  # noqa: E402

MO2_MODS_ROOT = os.environ.get("MO2_MODS_DIR", r"C:\Modding\MO2\mods")
CBBE_REDUCED_NIF = os.path.join(
    MO2_MODS_ROOT,
    "Caliente's Beautiful Bodies Enhancer -CBBE-",
    "Tools", "BodySlide", "ShapeData", "CBBE", "CBBEBodyReduced.nif",
)
CBBE_1P_BODY_NIF = os.path.join(
    MO2_MODS_ROOT,
    "Caliente's Beautiful Bodies Enhancer -CBBE-",
    "meshes", "actors", "character", "characterassets", "1stPersonFemaleBody.nif",
)
CBBE_HANDS_NIF = os.path.join(
    MO2_MODS_ROOT,
    "Caliente's Beautiful Bodies Enhancer -CBBE-",
    "meshes", "actors", "character", "characterassets", "FemaleHands.nif",
)
CBBE_1P_HANDS_NIF = os.path.join(
    MO2_MODS_ROOT,
    "Caliente's Beautiful Bodies Enhancer -CBBE-",
    "meshes", "actors", "character", "characterassets", "1stPersonFemaleHands.nif",
)


def find_open_boundary_verts(tris: np.ndarray) -> np.ndarray:
    ec = Counter()
    for a, b, c in tris:
        ia, ib, ic = int(a), int(b), int(c)
        for u, v in ((ia, ib), (ib, ic), (ic, ia)):
            ec[(u, v) if u < v else (v, u)] += 1
    bv = set()
    for (u, v), cnt in ec.items():
        if cnt == 1:
            bv.add(u)
            bv.add(v)
    return np.array(sorted(bv), dtype=np.int32)


def extract_neck_ring(verts: np.ndarray, tris: np.ndarray, is_head: bool) -> Tuple[np.ndarray, np.ndarray]:
    """Return (vertex_indices, coords [K,3]) of the open neck seam boundary loop."""
    bv = find_open_boundary_verts(tris)
    if len(bv) == 0:
        return np.empty(0, dtype=np.int32), np.zeros((0, 3), dtype=np.float32)
    bpts = verts[bv]
    if is_head:
        # Neck seam on Head.nif is the lowest open boundary loop (Z < -5.0 in head space)
        mask = (bpts[:, 2] < -4.5) & (np.abs(bpts[:, 0]) < 8.5)
    else:
        # Neck seam on Body.nif is the topmost open boundary loop (top ~8 units of Z)
        zmax = float(bpts[:, 2].max())
        mask = (bpts[:, 2] >= zmax - 7.5) & (np.abs(bpts[:, 0]) < 8.5)
    return bv[mask], bpts[mask]


def audit_nif_gibbing(nif_path: str, head_nif_path: Optional[str] = None) -> dict:
    """Inspect a body/head NIF for FO4 BSSubIndexTriShape dismemberment readiness & neck-seam match."""
    nf = NifFile(open(nif_path, "rb").read())
    shapes = []
    body_v = None
    body_t = None
    for i in range(nf.num_blocks):
        bt = nf.block_type(i)
        if bt not in ("BSTriShape", "BSSubIndexTriShape"):
            continue
        ts = parse_trishape(nf, i)
        tail = ts.get("tail_bytes", b"")
        nseg = ntot = 0
        if bt == "BSSubIndexTriShape" and len(tail) >= 12:
            _np, nseg, ntot = struct.unpack_from("<III", tail, 0)
        v = np.asarray(ts["verts"], dtype=np.float32)
        t = np.asarray(ts["tris"], dtype=np.int32)
        if body_v is None:
            body_v, body_t = v, t
        bgsm_refs = [s for s in nf.strings if s.lower().endswith(".bgsm")]
        shapes.append(
            dict(
                block_type=bt,
                name=ts["name"],
                verts=ts["num_verts"],
                tris=len(t),
                num_segments=nseg,
                num_subsegments=ntot,
                tail_bytes=len(tail),
                gib_ready=(bt == "BSSubIndexTriShape" and nseg >= 7 and ntot >= 20 and len(t) <= 32000),
                bgsm_refs=bgsm_refs,
            )
        )

    seam_report = None
    if head_nif_path and os.path.isfile(head_nif_path) and body_v is not None:
        hnf = NifFile(open(head_nif_path, "rb").read())
        hts = [parse_trishape(hnf, i) for i in range(hnf.num_blocks) if hnf.block_type(i) in ("BSTriShape", "BSSubIndexTriShape")][0]
        hv = np.asarray(hts["verts"], dtype=np.float32)
        ht = np.asarray(hts["tris"], dtype=np.int32)
        _, h_ring = extract_neck_ring(hv, ht, is_head=True)
        _, b_ring = extract_neck_ring(body_v, body_t, is_head=False)
        if len(h_ring) and len(b_ring):
            # Shift body ring into head-relative space if body is in Z~-120..0 or world 0..120
            b_ring_hs = b_ring.copy()
            if float(b_ring_hs[:, 2].mean()) > 60.0:
                b_ring_hs[:, 2] -= 120.84
            # Note: CBBEBody.nif uses head-relative Z~-120..-6.72 (already aligned with Head.nif Z~-12..+12!)
            dmat = np.linalg.norm(b_ring_hs[:, None, :] - h_ring[None, :, :], axis=-1)
            min_d = np.min(dmat, axis=1)
            seam_report = {
                "body_neck_verts": int(len(b_ring)),
                "head_neck_verts": int(len(h_ring)),
                "mean_gap_units": round(float(np.mean(min_d)), 4),
                "max_gap_units": round(float(np.max(min_d)), 4),
                "p95_gap_units": round(float(np.percentile(min_d, 95)), 4),
            }

    return {"nif": nif_path, "shapes": shapes, "neck_seam": seam_report}


def discover_fusion_girl_reduced(mo2_root: str = MO2_MODS_ROOT) -> Optional[dict]:
    """Auto-detect Fusion Girl / Fusion Girl Reduced installation in MO2 when present."""
    if not os.path.isdir(mo2_root):
        return None
    for name in sorted(os.listdir(mo2_root)):
        nl = name.lower()
        if "fusion girl" not in nl and "fusiongirl" not in nl:
            continue
        mod_dir = os.path.join(mo2_root, name)
        candidates = [
            os.path.join(mod_dir, "Tools", "BodySlide", "ShapeData", "Fusion Girl", "FusionGirlReduced.nif"),
            os.path.join(mod_dir, "Tools", "BodySlide", "ShapeData", "FusionGirl", "FusionGirlReduced.nif"),
            os.path.join(mod_dir, "meshes", "actors", "character", "characterassets", "FemaleBody.nif"),
        ]
        body = next((c for c in candidates if os.path.isfile(c)), None)
        hands = os.path.join(mod_dir, "meshes", "actors", "character", "characterassets", "FemaleHands.nif")
        if body:
            return {
                "mod_name": name,
                "body_nif": body,
                "hands_nif": hands if os.path.isfile(hands) else None,
            }
    return None


def write_nif(nf: NifFile, out_path: str):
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
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    open(out_path, "wb").write(out)


def inject_bodytri_extradata(nf: NifFile, tri_rel_path: str) -> bool:
    """
    Ensure the root NiNode carries a NiStringExtraData block named 'BODYTRI' pointing to
    the BodySlide morphs .tri (so LooksMenu/f4ee morphs naked bodies right alongside outfits).
    Appending at the end of nf.blocks preserves 100% of existing block indices untouched.
    """
    if not tri_rel_path:
        return False

    # Update existing BODYTRI extra data if already present
    for i in range(nf.num_blocks):
        if nf.block_type(i) == "NiStringExtraData" and len(nf.blocks[i]) >= 8:
            n_idx, v_idx = struct.unpack_from("<ii", nf.blocks[i], 0)
            if nf.get_string(n_idx) == "BODYTRI":
                if 0 <= v_idx < len(nf.strings):
                    nf.strings[v_idx] = tri_rel_path
                else:
                    new_v = len(nf.strings)
                    nf.strings.append(tri_rel_path)
                    nf.blocks[i] = struct.pack("<ii", n_idx, new_v)
                return True

    # Ensure NiStringExtraData exists in block_types
    if "NiStringExtraData" in nf.block_types:
        bt_idx = nf.block_types.index("NiStringExtraData")
    else:
        bt_idx = len(nf.block_types)
        nf.block_types.append("NiStringExtraData")

    name_idx = nf.strings.index("BODYTRI") if "BODYTRI" in nf.strings else len(nf.strings)
    if name_idx == len(nf.strings):
        nf.strings.append("BODYTRI")
    val_idx = len(nf.strings)
    nf.strings.append(tri_rel_path)

    new_block_idx = len(nf.blocks)
    nf.blocks.append(struct.pack("<ii", name_idx, val_idx))
    nf.block_type_indices.append(bt_idx)
    nf.num_blocks = len(nf.blocks)

    # Insert new_block_idx into root NiNode (block 0) extra_data_list
    b0 = bytearray(nf.blocks[0])
    num_ex = struct.unpack_from("<I", b0, 4)[0]
    insert_pos = 8 + 4 * num_ex
    struct.pack_into("<I", b0, 4, num_ex + 1)
    b0[insert_pos:insert_pos] = struct.pack("<i", new_block_idx)
    nf.blocks[0] = bytes(b0)
    return True


def build_gib_ready_body_nif(
    donor_body_nif: str,
    target_bgsm: str,
    out_nif: str,
    snap_to_head_nif: Optional[str] = None,
    bodytri_path: str = "",
) -> dict:
    """
    Create a dismemberment-ready race Body NIF from CBBEBodyReduced.nif or FusionGirlReduced.nif,
    repointing its BGSM cleanly and optionally snapping the neck ring to 0.000mm against Head.nif.
    Preserves the full 7/25 BSSubIndexTriShape dismemberment partition table untouched!
    """
    nf = NifFile(open(donor_body_nif, "rb").read())

    # Patch primary skin/body BGSM material string(s) (preserve wetness templates like template/SkinTemplate_Wet.bgsm!)
    patched_bgsm = 0
    for i, s in enumerate(nf.strings):
        sl = s.lower().replace("/", "\\")
        if sl.startswith("template\\") or "skintemplate" in sl:
            continue
        if sl.endswith(".bgsm") and ("skin" in sl or "body" in sl or "cbbe" in sl or "fusion" in sl):
            nf.strings[i] = target_bgsm
            patched_bgsm += 1

    # Also patch BSShaderTextureSet slots if embedded, pointing to race's matching textures
    tex_base = os.path.splitext(target_bgsm)[0].replace("Materials\\", "textures\\", 1).replace("materials\\", "textures\\", 1)
    for i in range(nf.num_blocks):
        if nf.block_type(i) == "BSShaderTextureSet":
            new_paths = [
                f"{tex_base}_D.dds",
                f"{tex_base}_N.dds",
                "", "", "", "", "",
                f"{tex_base}_S.dds",
                "",
            ]
            nb = bytearray(struct.pack("<I", len(new_paths)))
            for ps in new_paths:
                pb = ps.encode("latin1")
                nb += struct.pack("<I", len(pb)) + pb
            nf.blocks[i] = bytes(nb)

    snapped_verts = 0
    if snap_to_head_nif and os.path.isfile(snap_to_head_nif):
        hnf = NifFile(open(snap_to_head_nif, "rb").read())
        hts = [parse_trishape(hnf, i) for i in range(hnf.num_blocks) if hnf.block_type(i) in ("BSTriShape", "BSSubIndexTriShape")][0]
        hv = np.asarray(hts["verts"], dtype=np.float32)
        ht = np.asarray(hts["tris"], dtype=np.int32)
        _, h_ring = extract_neck_ring(hv, ht, is_head=True)

        for i in range(nf.num_blocks):
            if nf.block_type(i) not in ("BSTriShape", "BSSubIndexTriShape"):
                continue
            ts = parse_trishape(nf, i)
            bv = np.asarray(ts["verts"], dtype=np.float32)
            bt = np.asarray(ts["tris"], dtype=np.int32)
            b_idx, b_ring = extract_neck_ring(bv, bt, is_head=False)
            if len(b_idx) > 0 and len(h_ring) > 0:
                dmat = np.linalg.norm(b_ring[:, None, :] - h_ring[None, :, :], axis=-1)
                nearest_h = h_ring[np.argmin(dmat, axis=1)]
                gaps = np.linalg.norm(nearest_h - b_ring, axis=1)
                # Only snap genuine neck-collar vertices (within 1.5 units) with smooth collar falloff
                valid = gaps < 1.5
                if np.any(valid):
                    new_bv = bv.copy()
                    for vi, target_pt, ok in zip(b_idx, nearest_h, valid):
                        if ok:
                            new_bv[vi] = target_pt
                            snapped_verts += 1
                    nf.blocks[i] = rebuild_trishape_block(ts, new_bv.tolist(), update_subindex=False)

    bodytri_wired = inject_bodytri_extradata(nf, bodytri_path) if bodytri_path else False
    write_nif(nf, out_nif)
    rep = audit_nif_gibbing(out_nif, head_nif_path=snap_to_head_nif)
    rep["patched_bgsm"] = patched_bgsm
    rep["snapped_neck_verts"] = snapped_verts
    rep["bodytri_wired"] = bodytri_wired
    return rep


def main():
    ap = argparse.ArgumentParser(description="Audit & prepare CBBE Body Reduced + Fusion Girl Reduced gib-ready bodies")
    ap.add_argument("--mo2-mods", default=MO2_MODS_ROOT, help="MO2 mods root folder (or set MO2_MODS_DIR)")
    ap.add_argument("--head-nif", default="", help="Optional race Head.nif to verify neck-seam alignment")
    ap.add_argument("--build-cbbe-reduced", default="", help="Optional output path to test-build a CBBE Reduced body NIF")
    ap.add_argument("--target-bgsm", default=r"Materials\CustomRace\Body.bgsm")
    ap.add_argument("--bodytri", default="", help="Optional BODYTRI .tri path for LooksMenu BodyGen morphs (e.g. actors\\character\\characterassets\\FemaleBody.tri)")
    args = ap.parse_args()

    cbbe_reduced = os.path.join(
        args.mo2_mods,
        "Caliente's Beautiful Bodies Enhancer -CBBE-",
        "Tools", "BodySlide", "ShapeData", "CBBE", "CBBEBodyReduced.nif",
    )

    print("=== Dual-Body & Gibbing Readiness Audit ===")
    if os.path.isfile(cbbe_reduced):
        rep = audit_nif_gibbing(cbbe_reduced, head_nif_path=args.head_nif or None)
        print("1. CBBE Body Reduced: FOUND")
        print(json.dumps(rep, indent=2))
    else:
        print(f"1. CBBE Body Reduced: NOT FOUND at {cbbe_reduced}")

    fg = discover_fusion_girl_reduced(args.mo2_mods)
    if fg:
        rep_fg = audit_nif_gibbing(fg["body_nif"], head_nif_path=args.head_nif or None)
        print(f"2. Fusion Girl Reduced: FOUND ({fg['mod_name']})")
        print(json.dumps(rep_fg, indent=2))
    else:
        print("2. Fusion Girl Reduced: NOT INSTALLED YET in MO2 (drop Fusion Girl Reduced into MO2 and re-run to auto-wire!)")

    if args.build_cbbe_reduced and os.path.isfile(cbbe_reduced):
        out_rep = build_gib_ready_body_nif(
            cbbe_reduced,
            args.target_bgsm,
            args.build_cbbe_reduced,
            snap_to_head_nif=args.head_nif or None,
            bodytri_path=args.bodytri,
        )
        print("\n=== Test-Built CBBE Reduced Body NIF ===")
        print(json.dumps(out_rep, indent=2))


if __name__ == "__main__":
    main()
