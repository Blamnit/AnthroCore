#!/usr/bin/env python3
"""
Fallout 4 (20.2.0.7 / UV 12 / BS 130) NIF Mesh Reader & Writer.
Handles BSTriShape and BSSubIndexTriShape (skinned & unskinned),
BSSkin::Instance, BSSkin::BoneData, NiNode transforms, and material string swaps.
"""
import json
import math
import os
import struct
import sys

_TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)
from nif_tool import NifFile

# FO4 VertexDesc flags (bits 44..53 of uint64 VertexDesc)
VF_VERTEX    = 1 << 0   # 0x001
VF_UV        = 1 << 1   # 0x002
VF_UV2       = 1 << 2   # 0x004
VF_NORMAL    = 1 << 3   # 0x008
VF_TANGENT   = 1 << 4   # 0x010
VF_COLORS    = 1 << 5   # 0x020
VF_SKINNED   = 1 << 6   # 0x040
VF_LANDDATA  = 1 << 7   # 0x080
VF_EYEDATA   = 1 << 8   # 0x100
VF_INSTANCE  = 1 << 9   # 0x200
VF_FULLPREC  = 1 << 10  # 0x400


def half_to_float(h: int) -> float:
    return struct.unpack("<e", struct.pack("<H", h))[0]


def float_to_half(f: float) -> int:
    # Clamp to float16 range to avoid OverflowError
    if f > 65504.0:
        f = 65504.0
    elif f < -65504.0:
        f = -65504.0
    return struct.unpack("<H", struct.pack("<e", f))[0]


def snorm_byte_to_float(b: int) -> float:
    return (b / 255.0) * 2.0 - 1.0


def float_to_snorm_byte(f: float) -> int:
    v = int(round(((max(-1.0, min(1.0, f)) + 1.0) * 0.5) * 255.0))
    return max(0, min(255, v))


def parse_vdesc(vdesc: int) -> dict:
    # Layout of uint64 VertexDesc in FO4:
    # bits  0.. 3: vertexSize / 4
    # bits  4.. 7: vertex offset / 4 (always 0 or 4?)
    # bits  8..11: uv1 offset / 4
    # bits 12..15: uv2 offset / 4
    # bits 16..19: normal offset / 4
    # bits 20..23: tangent offset / 4
    # bits 24..27: color offset / 4
    # bits 28..31: skin offset / 4
    # bits 32..35: eye offset / 4
    # bits 44..55: flags
    return {
        "raw": vdesc,
        "vsize": (vdesc & 0xF) * 4,
        "flags": (vdesc >> 44) & 0xFFF,
    }


def parse_trishape(nf: NifFile, idx: int) -> dict:
    b = nf.blocks[idx]
    p = 0
    name_idx = struct.unpack_from("<i", b, p)[0]; p += 4
    num_extra = struct.unpack_from("<I", b, p)[0]; p += 4
    extras = list(struct.unpack_from(f"<{num_extra}i", b, p)); p += 4 * num_extra
    ctrl = struct.unpack_from("<i", b, p)[0]; p += 4
    flags = struct.unpack_from("<I", b, p)[0]; p += 4
    tx, ty, tz = struct.unpack_from("<3f", b, p); p += 12
    rot = struct.unpack_from("<9f", b, p); p += 36
    scale = struct.unpack_from("<f", b, p)[0]; p += 4
    coll = struct.unpack_from("<i", b, p)[0]; p += 4
    bsphere = struct.unpack_from("<4f", b, p); p += 16
    skin = struct.unpack_from("<i", b, p)[0]; p += 4
    shader = struct.unpack_from("<i", b, p)[0]; p += 4
    alpha = struct.unpack_from("<i", b, p)[0]; p += 4
    vdesc_raw = struct.unpack_from("<Q", b, p)[0]; p += 8
    vd = parse_vdesc(vdesc_raw)
    num_tris, num_verts, data_size = struct.unpack_from("<IHI", b, p); p += 10

    header_end = p
    vsize = vd["vsize"]
    vflags = vd["flags"]
    full_prec = bool(vflags & VF_FULLPREC)

    verts = []
    uvs = []
    normals = []
    tangents = []
    bitangents_x = []
    colors = []
    weights = []
    bone_indices = []
    eyedata = []

    v_start = p
    if data_size > 0 and num_verts > 0:
        for vi in range(num_verts):
            vp = v_start + vi * vsize
            if full_prec:
                vx, vy, vz, bx = struct.unpack_from("<4f", b, vp); vp += 16
            else:
                vx, vy, vz, bx = struct.unpack_from("<4e", b, vp); vp += 8
            verts.append((float(vx), float(vy), float(vz)))
            bitangents_x.append(float(bx))

            if vflags & VF_UV:
                u, v = struct.unpack_from("<2e", b, vp); vp += 4
                uvs.append((float(u), float(v)))
            if vflags & VF_NORMAL:
                nx, ny, nz, by = struct.unpack_from("<4B", b, vp); vp += 4
                normals.append((snorm_byte_to_float(nx), snorm_byte_to_float(ny), snorm_byte_to_float(nz)))
            if vflags & VF_TANGENT:
                tx_, ty_, tz_, bz = struct.unpack_from("<4B", b, vp); vp += 4
                tangents.append((snorm_byte_to_float(tx_), snorm_byte_to_float(ty_), snorm_byte_to_float(tz_)))
            if vflags & VF_COLORS:
                cr, cg, cb, ca = struct.unpack_from("<4B", b, vp); vp += 4
                colors.append((cr, cg, cb, ca))
            if vflags & VF_SKINNED:
                w0, w1, w2, w3 = struct.unpack_from("<4e", b, vp); vp += 8
                b0, b1, b2, b3 = struct.unpack_from("<4B", b, vp); vp += 4
                weights.append((float(w0), float(w1), float(w2), float(w3)))
                bone_indices.append((b0, b1, b2, b3))
            if vflags & VF_EYEDATA:
                ed = struct.unpack_from("<f", b, vp)[0]; vp += 4
                eyedata.append(ed)
            assert vp == v_start + (vi + 1) * vsize, f"Vertex parse mismatch: {vp - (v_start + vi*vsize)} vs {vsize} (vflags=0x{vflags:x})"

    tri_start = v_start + num_verts * vsize
    tris = []
    if data_size > 0 and num_tris > 0:
        for ti in range(num_tris):
            t0, t1, t2 = struct.unpack_from("<3H", b, tri_start + ti * 6)
            tris.append((t0, t1, t2))

    tail_offset = header_end + data_size
    tail_bytes = b[tail_offset:]

    return {
        "idx": idx,
        "type": nf.block_type(idx),
        "name_idx": name_idx,
        "name": nf.get_string(name_idx),
        "extras": extras,
        "ctrl": ctrl,
        "flags": flags,
        "translation": (tx, ty, tz),
        "rotation": rot,
        "scale": scale,
        "coll": coll,
        "bsphere": bsphere,
        "skin": skin,
        "shader": shader,
        "alpha": alpha,
        "vdesc": vdesc_raw,
        "vsize": vsize,
        "vflags": vflags,
        "num_tris": num_tris,
        "num_verts": num_verts,
        "data_size": data_size,
        "header_bytes": b[:header_end - 18],  # everything before vdesc + counts + data_size
        "verts": verts,
        "uvs": uvs,
        "normals": normals,
        "tangents": tangents,
        "bitangents_x": bitangents_x,
        "colors": colors,
        "weights": weights,
        "bone_indices": bone_indices,
        "eyedata": eyedata,
        "tris": tris,
        "tail_bytes": tail_bytes,
    }


def parse_skin_instance(nf: NifFile, skin_idx: int) -> dict:
    b = nf.blocks[skin_idx]
    sk_root, bone_data_idx, num_bones = struct.unpack_from("<iiI", b, 0)
    bone_blocks = list(struct.unpack_from(f"<{num_bones}i", b, 12))
    bone_names = [nf.get_string(struct.unpack_from("<i", nf.blocks[bi], 0)[0]) for bi in bone_blocks]
    return {
        "skeleton_root": sk_root,
        "bone_data_idx": bone_data_idx,
        "bone_blocks": bone_blocks,
        "bone_names": bone_names,
    }


def parse_bone_data(nf: NifFile, bd_idx: int) -> list:
    b = nf.blocks[bd_idx]
    num_bones = struct.unpack_from("<I", b, 0)[0]
    p = 4
    bones = []
    for _ in range(num_bones):
        bs = struct.unpack_from("<4f", b, p); p += 16
        rot = struct.unpack_from("<9f", b, p); p += 36
        trans = struct.unpack_from("<3f", b, p); p += 12
        scale = struct.unpack_from("<f", b, p)[0]; p += 4
        bones.append({"bsphere": bs, "rot": rot, "trans": trans, "scale": scale})
    assert p == len(b), f"BoneData parse mismatch: {p} != {len(b)}"
    return bones


def compute_bsphere(verts: list) -> tuple:
    if not verts:
        return (0.0, 0.0, 0.0, 0.0)
    xs = [v[0] for v in verts]
    ys = [v[1] for v in verts]
    zs = [v[2] for v in verts]
    cx = 0.5 * (min(xs) + max(xs))
    cy = 0.5 * (min(ys) + max(ys))
    cz = 0.5 * (min(zs) + max(zs))
    r = max(math.sqrt((v[0]-cx)**2 + (v[1]-cy)**2 + (v[2]-cz)**2) for v in verts)
    return (cx, cy, cz, r)


def compute_normals_and_tangents(verts: list, uvs: list, tris: list) -> tuple:
    n = len(verts)
    nrm = [[0.0, 0.0, 0.0] for _ in range(n)]
    tan = [[0.0, 0.0, 0.0] for _ in range(n)]
    bit = [[0.0, 0.0, 0.0] for _ in range(n)]

    for i0, i1, i2 in tris:
        v0, v1, v2 = verts[i0], verts[i1], verts[i2]
        e1 = (v1[0]-v0[0], v1[1]-v0[1], v1[2]-v0[2])
        e2 = (v2[0]-v0[0], v2[1]-v0[1], v2[2]-v0[2])
        fn = (
            e1[1]*e2[2] - e1[2]*e2[1],
            e1[2]*e2[0] - e1[0]*e2[2],
            e1[0]*e2[1] - e1[1]*e2[0],
        )
        for i in (i0, i1, i2):
            nrm[i][0] += fn[0]; nrm[i][1] += fn[1]; nrm[i][2] += fn[2]

        if uvs:
            uv0, uv1, uv2 = uvs[i0], uvs[i1], uvs[i2]
            du1, dv1 = uv1[0]-uv0[0], uv1[1]-uv0[1]
            du2, dv2 = uv2[0]-uv0[0], uv2[1]-uv0[1]
            det = du1*dv2 - du2*dv1
            if abs(det) > 1e-10:
                inv = 1.0 / det
                t = ((e1[0]*dv2 - e2[0]*dv1)*inv, (e1[1]*dv2 - e2[1]*dv1)*inv, (e1[2]*dv2 - e2[2]*dv1)*inv)
                bt = ((e2[0]*du1 - e1[0]*du2)*inv, (e2[1]*du1 - e1[1]*du2)*inv, (e2[2]*du1 - e1[2]*du2)*inv)
                for i in (i0, i1, i2):
                    tan[i][0] += t[0]; tan[i][1] += t[1]; tan[i][2] += t[2]
                    bit[i][0] += bt[0]; bit[i][1] += bt[1]; bit[i][2] += bt[2]

    out_n, out_t, out_b = [], [], []
    for i in range(n):
        nx, ny, nz = nrm[i]
        nl = math.sqrt(nx*nx + ny*ny + nz*nz)
        if nl > 1e-8:
            nx /= nl; ny /= nl; nz /= nl
        else:
            nx, ny, nz = 0.0, 0.0, 1.0
        out_n.append((nx, ny, nz))

        # Gram-Schmidt orthogonalize tangent
        tx, ty, tz = tan[i]
        dot = nx*tx + ny*ty + nz*tz
        tx -= nx*dot; ty -= ny*dot; tz -= nz*dot
        tl = math.sqrt(tx*tx + ty*ty + tz*tz)
        if tl > 1e-8:
            tx /= tl; ty /= tl; tz /= tl
        else:
            # fallback orthogonal vector
            ax, ay, az = (1.0, 0.0, 0.0) if abs(nx) < 0.9 else (0.0, 1.0, 0.0)
            tx, ty, tz = (ny*az - nz*ay, nz*ax - nx*az, nx*ay - ny*ax)
            tl = math.sqrt(tx*tx + ty*ty + tz*tz) or 1.0
            tx /= tl; ty /= tl; tz /= tl
        out_t.append((tx, ty, tz))

        # Bitangent
        bx, by, bz = bit[i]
        bl = math.sqrt(bx*bx + by*by + bz*bz)
        if bl > 1e-8:
            bx /= bl; by /= bl; bz /= bl
        else:
            bx, by, bz = (ny*tz - nz*ty, nz*tx - nx*tz, nx*ty - ny*tx)
        out_b.append((bx, by, bz))

    return out_n, out_t, out_b


def rebuild_trishape_block(ts: dict, new_verts: list, new_uvs: list = None,
                           new_tris: list = None, new_weights: list = None,
                           new_bone_indices: list = None, new_normals: list = None,
                           new_colors: list = None, update_subindex: bool = False) -> bytes:
    """Rebuild a BSTriShape / BSSubIndexTriShape block cleanly."""
    verts = new_verts
    uvs = new_uvs if new_uvs is not None else ts["uvs"]
    tris = new_tris if new_tris is not None else ts["tris"]
    weights = new_weights if new_weights is not None else ts["weights"]
    bone_indices = new_bone_indices if new_bone_indices is not None else ts["bone_indices"]
    colors = new_colors if new_colors is not None else ts["colors"]
    eyedata = ts["eyedata"]

    vflags = ts["vflags"]
    vsize = ts["vsize"]
    full_prec = bool(vflags & VF_FULLPREC)

    comp_n, comp_t, comp_b = compute_normals_and_tangents(verts, uvs, tris)
    normals = new_normals if new_normals is not None else comp_n
    tangents = comp_t
    bitangents = comp_b

    # Update bounding sphere in header_bytes (last 16 + 12 = 28 bytes before vdesc)
    hdr = bytearray(ts["header_bytes"])
    bs = compute_bsphere(verts)
    # In header_bytes, the last 28 bytes are: bsphere (16), skin (4), shader (4), alpha (4)
    struct.pack_into("<4f", hdr, len(hdr) - 28, *bs)

    vbuf = bytearray()
    for i in range(len(verts)):
        vx, vy, vz = verts[i]
        bx, by, bz = bitangents[i]
        if full_prec:
            vbuf += struct.pack("<4f", vx, vy, vz, bx)
        else:
            vbuf += struct.pack("<4H", float_to_half(vx), float_to_half(vy), float_to_half(vz), float_to_half(bx))

        if vflags & VF_UV:
            u, v = uvs[i]
            vbuf += struct.pack("<2H", float_to_half(u), float_to_half(v))
        if vflags & VF_NORMAL:
            nx, ny, nz = normals[i]
            vbuf += struct.pack("<4B", float_to_snorm_byte(nx), float_to_snorm_byte(ny),
                                float_to_snorm_byte(nz), float_to_snorm_byte(by))
        if vflags & VF_TANGENT:
            tx_, ty_, tz_ = tangents[i]
            vbuf += struct.pack("<4B", float_to_snorm_byte(tx_), float_to_snorm_byte(ty_),
                                float_to_snorm_byte(tz_), float_to_snorm_byte(bz))
        if vflags & VF_COLORS:
            cr, cg, cb, ca = colors[i] if i < len(colors) else (255, 255, 255, 255)
            vbuf += struct.pack("<4B", cr, cg, cb, ca)
        if vflags & VF_SKINNED:
            w0, w1, w2, w3 = weights[i]
            b0, b1, b2, b3 = bone_indices[i]
            vbuf += struct.pack("<4H4B",
                                float_to_half(w0), float_to_half(w1), float_to_half(w2), float_to_half(w3),
                                b0, b1, b2, b3)
        if vflags & VF_EYEDATA:
            ed = eyedata[i] if i < len(eyedata) else 0.0
            vbuf += struct.pack("<f", ed)

    tbuf = bytearray()
    for t0, t1, t2 in tris:
        tbuf += struct.pack("<3H", t0, t1, t2)

    data_size = len(vbuf) + len(tbuf)
    tail = ts["tail_bytes"]
    if update_subindex and ts["type"] == "BSSubIndexTriShape" and len(tail) >= 12:
        # Fallout 4 BSSubIndexTriShape segmentation table:
        # When numSegments == totalSegments (no subsegments / no extra segment data):
        #   uint32 numPrimitives, uint32 numSegments, uint32 totalSegments
        #   followed by numSegments * (startIndex, numPrimitives, parentArrayIndex=0xFFFFFFFF, numSubSegments=0)
        #   and ZERO trailing bytes! (Extra data + SSF ONLY exists when numSegments < totalSegments!)
        # Match CougarFemTail.nif's exact 76-byte 4-segment format (seg[3] = full mesh, 0 trailing bytes).
        tb = bytearray()
        tb += struct.pack("<III", len(tris), 4, 4)
        tb += struct.pack("<IIII", 0, 0, 0xFFFFFFFF, 0)
        tb += struct.pack("<IIII", 0, 0, 0xFFFFFFFF, 0)
        tb += struct.pack("<IIII", 0, 0, 0xFFFFFFFF, 0)
        tb += struct.pack("<IIII", 0, len(tris), 0xFFFFFFFF, 0)
        tail = bytes(tb)

    out = bytes(hdr) + struct.pack("<QIHI", ts["vdesc"], len(tris), len(verts), data_size) + bytes(vbuf) + bytes(tbuf) + tail
    return out


def export_nif_to_json(nif_path: str, json_path: str):
    nf = NifFile(open(nif_path, "rb").read())
    shapes = []
    for i in range(nf.num_blocks):
        if "TriShape" in nf.block_type(i):
            ts = parse_trishape(nf, i)
            skin_info = parse_skin_instance(nf, ts["skin"]) if ts["skin"] >= 0 else None
            shapes.append({
                "idx": i,
                "name": ts["name"],
                "type": ts["type"],
                "verts": ts["verts"],
                "uvs": ts["uvs"],
                "normals": ts["normals"],
                "tris": ts["tris"],
                "weights": ts["weights"],
                "bone_indices": ts["bone_indices"],
                "bone_names": skin_info["bone_names"] if skin_info else [],
                "bsphere": ts["bsphere"],
                "vflags": ts["vflags"],
            })
    # Also export NiNode bone world transforms
    nodes = {}
    for i in range(nf.num_blocks):
        if nf.block_type(i) in ("NiNode", "BSFadeNode"):
            nd = nf.parse_ninode(i)
            nodes[nd["name"]] = {
                "idx": i,
                "translation": nd["translation"],
                "rotation": nd["rotation"],
                "scale": nd["scale"],
                "children": nd["children"],
            }
    with open(json_path, "w") as f:
        json.dump({"nif": nif_path, "shapes": shapes, "nodes": nodes}, f)


if __name__ == "__main__":
    # Self-test on reference NIFs
    for path in sys.argv[1:]:
        nf = NifFile(open(path, "rb").read())
        print(f"=== {os.path.basename(path)} ===")
        for i in range(nf.num_blocks):
            if "TriShape" in nf.block_type(i):
                ts = parse_trishape(nf, i)
                sk = parse_skin_instance(nf, ts["skin"]) if ts["skin"] >= 0 else None
                bnames = sk["bone_names"] if sk else []
                # Round-trip byte check on tail & size
                rebuilt = rebuild_trishape_block(ts, ts["verts"])
                print(f"  [{i}] {ts['type']} '{ts['name']}': verts={ts['num_verts']}, tris={ts['num_tris']}, "
                      f"vsize={ts['vsize']}, vflags=0x{ts['vflags']:03x}, tail={len(ts['tail_bytes'])}B, "
                      f"bones={len(bnames)} {bnames[:8]}, rebuilt_match={len(rebuilt)==len(nf.blocks[i])}")
