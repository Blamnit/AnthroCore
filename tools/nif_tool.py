#!/usr/bin/env python3
"""
Fallout 4 NIF (20.2.0.7 / UserVer 12 / BS 130) inspector and NiNode patcher.
Preserves all existing blocks (including bhkNPCollisionObject, BSTriShape,
BSConnectPoint::Parents) byte-for-byte while cleanly parsing/updating header
and root BSFadeNode children.
"""
import math
import struct
import sys


class NifFile:
    def __init__(self, data: bytes):
        self.raw = data
        self._parse(data)

    def _parse(self, data: bytes):
        pos = 0
        nl = data.index(b"\n")
        self.header_str = data[:nl + 1]
        pos = nl + 1

        self.version, self.endian, self.user_version, self.num_blocks, self.user_version2 = struct.unpack_from(
            "<IBIII", data, pos
        )
        pos += 17

        # Export info: 4 sized-byte strings in FO4 (BS 130), 3 in earlier versions
        num_export_strings = 4 if self.user_version2 >= 130 else 3
        self.export_strings = []
        for _ in range(num_export_strings):
            slen = data[pos]
            pos += 1
            self.export_strings.append(data[pos:pos + slen])
            pos += slen

        # Block types
        num_types = struct.unpack_from("<H", data, pos)[0]
        pos += 2
        self.block_types = []
        for _ in range(num_types):
            slen = struct.unpack_from("<I", data, pos)[0]
            pos += 4
            self.block_types.append(data[pos:pos + slen].decode("latin1"))
            pos += slen

        # Block type indices
        self.block_type_indices = list(struct.unpack_from(f"<{self.num_blocks}H", data, pos))
        pos += 2 * self.num_blocks

        # Block sizes
        self.block_sizes = list(struct.unpack_from(f"<{self.num_blocks}I", data, pos))
        pos += 4 * self.num_blocks

        # String table
        num_strings, self.max_string_len = struct.unpack_from("<II", data, pos)
        pos += 8
        self.strings = []
        for _ in range(num_strings):
            slen = struct.unpack_from("<I", data, pos)[0]
            pos += 4
            self.strings.append(data[pos:pos + slen].decode("latin1"))
            pos += slen

        # Groups
        num_groups = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        self.groups = list(struct.unpack_from(f"<{num_groups}I", data, pos))
        pos += 4 * num_groups

        self.header_end = pos

        # Blocks
        self.blocks = []
        for i, sz in enumerate(self.block_sizes):
            self.blocks.append(data[pos:pos + sz])
            pos += sz

        # Footer
        self.footer = data[pos:]
        num_roots = struct.unpack_from("<I", self.footer, 0)[0]
        self.roots = list(struct.unpack_from(f"<{num_roots}i", self.footer, 4))
        assert len(self.footer) == 4 + 4 * num_roots, f"Unexpected footer len {len(self.footer)}"

    def block_type(self, idx: int) -> str:
        return self.block_types[self.block_type_indices[idx]]

    def get_string(self, idx: int) -> str:
        if idx < 0 or idx >= len(self.strings):
            return f"<idx:{idx}>"
        return self.strings[idx]

    def parse_ninode(self, idx: int) -> dict:
        b = self.blocks[idx]
        p = 0
        name_idx = struct.unpack_from("<i", b, p)[0]; p += 4
        num_extra = struct.unpack_from("<I", b, p)[0]; p += 4
        extras = list(struct.unpack_from(f"<{num_extra}i", b, p)); p += 4 * num_extra
        controller = struct.unpack_from("<i", b, p)[0]; p += 4
        flags = struct.unpack_from("<I", b, p)[0]; p += 4
        tx, ty, tz = struct.unpack_from("<3f", b, p); p += 12
        rot = struct.unpack_from("<9f", b, p); p += 36
        scale = struct.unpack_from("<f", b, p)[0]; p += 4
        collision = struct.unpack_from("<i", b, p)[0]; p += 4
        num_children = struct.unpack_from("<I", b, p)[0]; p += 4
        children = list(struct.unpack_from(f"<{num_children}i", b, p)); p += 4 * num_children
        effects = []
        if self.user_version2 < 130:
            num_effects = struct.unpack_from("<I", b, p)[0]; p += 4
            effects = list(struct.unpack_from(f"<{num_effects}i", b, p)); p += 4 * num_effects
        assert p == len(b), f"NiNode/BSFadeNode parse mismatch: {p} != {len(b)} (type={self.block_type(idx)})"
        return {
            "name_idx": name_idx,
            "name": self.get_string(name_idx),
            "extras": extras,
            "controller": controller,
            "flags": flags,
            "translation": (tx, ty, tz),
            "rotation": rot,
            "scale": scale,
            "collision": collision,
            "children": children,
            "effects": effects,
        }

    @staticmethod
    def build_ninode(name_idx: int, translation=(0.0, 0.0, 0.0), yaw_deg=0.0,
                     flags=14, extras=(), controller=-1, collision=-1, children=(), effects=(), scale=1.0, bs_ver=130) -> bytes:
        rad = math.radians(yaw_deg)
        c = math.cos(rad)
        s = math.sin(rad)
        rot = (c, -s, 0.0,
               s,  c, 0.0,
               0.0, 0.0, 1.0)
        out = bytearray()
        out += struct.pack("<i", name_idx)
        out += struct.pack("<I", len(extras))
        for e in extras:
            out += struct.pack("<i", e)
        out += struct.pack("<i", controller)
        out += struct.pack("<I", flags)
        out += struct.pack("<3f", *translation)
        out += struct.pack("<9f", *rot)
        out += struct.pack("<f", scale)
        out += struct.pack("<i", collision)
        out += struct.pack("<I", len(children))
        for ch in children:
            out += struct.pack("<i", ch)
        if bs_ver < 130:
            out += struct.pack("<I", len(effects))
            for ef in effects:
                out += struct.pack("<i", ef)
        return bytes(out)

    @staticmethod
    def serialize_ninode(d: dict, bs_ver=130) -> bytes:
        out = bytearray()
        out += struct.pack("<i", d["name_idx"])
        out += struct.pack("<I", len(d["extras"]))
        for e in d["extras"]:
            out += struct.pack("<i", e)
        out += struct.pack("<i", d["controller"])
        out += struct.pack("<I", d["flags"])
        out += struct.pack("<3f", *d["translation"])
        out += struct.pack("<9f", *d["rotation"])
        out += struct.pack("<f", d["scale"])
        out += struct.pack("<i", d["collision"])
        out += struct.pack("<I", len(d["children"]))
        for ch in d["children"]:
            out += struct.pack("<i", ch)
        if bs_ver < 130:
            out += struct.pack("<I", len(d["effects"]))
            for ef in d["effects"]:
                out += struct.pack("<i", ef)
        return bytes(out)

    def parse_connect_points(self, idx: int):
        b = self.blocks[idx]
        p = 0
        name_idx = struct.unpack_from("<i", b, p)[0]; p += 4
        num_pts = struct.unpack_from("<I", b, p)[0]; p += 4
        pts = []
        for _ in range(num_pts):
            plen = struct.unpack_from("<I", b, p)[0]; p += 4
            parent = b[p:p + plen].decode("latin1"); p += plen
            nlen = struct.unpack_from("<I", b, p)[0]; p += 4
            name = b[p:p + nlen].decode("latin1"); p += nlen
            qx, qy, qz, qw = struct.unpack_from("<4f", b, p); p += 16
            tx, ty, tz = struct.unpack_from("<3f", b, p); p += 12
            scale = struct.unpack_from("<f", b, p)[0]; p += 4
            pts.append((parent, name, (tx, ty, tz), (qx, qy, qz, qw), scale))
        return self.get_string(name_idx), pts

    def parse_bstrishape_bounds(self, idx: int):
        b = self.blocks[idx]
        p = 0
        name_idx = struct.unpack_from("<i", b, p)[0]; p += 4
        num_extra = struct.unpack_from("<I", b, p)[0]; p += 4
        p += 4 * num_extra
        p += 4  # controller
        flags = struct.unpack_from("<I", b, p)[0]; p += 4
        tx, ty, tz = struct.unpack_from("<3f", b, p); p += 12
        rot = struct.unpack_from("<9f", b, p); p += 36
        scale = struct.unpack_from("<f", b, p)[0]; p += 4
        collision = struct.unpack_from("<i", b, p)[0]; p += 4
        # bounding sphere
        cx, cy, cz, radius = struct.unpack_from("<4f", b, p); p += 16
        skin, shader, alpha = struct.unpack_from("<3i", b, p); p += 12
        # vertex desc (8 bytes)
        vdesc = b[p:p + 8]; p += 8
        vsize = vdesc[0] * 4
        num_tris, num_verts, data_size = struct.unpack_from("<IHI", b, p); p += 10
        # Read vertex positions (first 6 or 12 bytes of each vertex depending on FullPrecision flag)
        # In FO4 BSTriShape, flags byte vdesc[5] bit 6 (0x40) = FullPrecision (float3), else half-float4 (8 bytes)
        full_prec = bool(vdesc[5] & 0x40)
        has_vert = bool(vdesc[4] & 0x10)
        xs, ys, zs = [], [], []
        vstart = p
        if has_vert and num_verts > 0 and vsize > 0 and data_size > 0:
            for vi in range(num_verts):
                vp = vstart + vi * vsize
                if full_prec:
                    vx, vy, vz = struct.unpack_from("<3f", b, vp)
                else:
                    vx, vy, vz = struct.unpack_from("<3e", b, vp)
                # Apply local transform
                rx = rot[0]*vx + rot[1]*vy + rot[2]*vz
                ry = rot[3]*vx + rot[4]*vy + rot[5]*vz
                rz = rot[6]*vx + rot[7]*vy + rot[8]*vz
                xs.append(rx * scale + tx)
                ys.append(ry * scale + ty)
                zs.append(rz * scale + tz)
        bbox = None
        if xs:
            bbox = ((min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs)))
        return {
            "name": self.get_string(name_idx),
            "translation": (tx, ty, tz),
            "bounding_sphere": (cx, cy, cz, radius),
            "num_verts": num_verts,
            "num_tris": num_tris,
            "bbox": bbox,
        }

    def add_string(self, s: str) -> int:
        if s in self.strings:
            return self.strings.index(s)
        idx = len(self.strings)
        self.strings.append(s)
        if len(s) > self.max_string_len:
            self.max_string_len = len(s)
        return idx

    def ensure_block_type(self, tname: str) -> int:
        if tname in self.block_types:
            return self.block_types.index(tname)
        idx = len(self.block_types)
        self.block_types.append(tname)
        return idx

    def add_child_ninodes(self, parent_idx: int, nodes: list):
        """Adds new NiNodes as direct children of parent_idx (e.g. root or Car01).
        nodes: list of (name, (x, y, z), yaw_deg)"""
        ninode_type = self.ensure_block_type("NiNode")
        assert self.block_type(parent_idx) in ("BSFadeNode", "NiNode")
        parent_data = self.parse_ninode(parent_idx)

        new_indices = []
        for name, pos_xyz, yaw_deg in nodes:
            name_idx = self.add_string(name)
            blk = self.build_ninode(name_idx, translation=pos_xyz, yaw_deg=yaw_deg)
            new_idx = len(self.blocks)
            self.blocks.append(blk)
            self.block_type_indices.append(ninode_type)
            self.block_sizes.append(len(blk))
            new_indices.append(new_idx)

        parent_data["children"].extend(new_indices)
        new_parent_blk = self.serialize_ninode(parent_data)
        self.blocks[parent_idx] = new_parent_blk
        self.block_sizes[parent_idx] = len(new_parent_blk)
        self.num_blocks = len(self.blocks)
        return new_indices

    def add_root_ninodes(self, nodes: list):
        """nodes: list of (name, (x, y, z), yaw_deg)"""
        return self.add_child_ninodes(self.roots[0], nodes)

    def hide_all_trishapes(self) -> int:
        """Sets NiAVObject Hidden flag (bit 0) on every BSTriShape without altering Havok collision."""
        hidden_count = 0
        for i in range(self.num_blocks):
            if self.block_type(i) == "BSTriShape":
                b = bytearray(self.blocks[i])
                p = 4  # name_idx
                num_extra = struct.unpack_from("<I", b, p)[0]
                p += 4 + 4 * num_extra
                p += 4  # controller
                flags = struct.unpack_from("<I", b, p)[0]
                struct.pack_into("<I", b, p, flags | 1)  # bit 0 = Hidden
                self.blocks[i] = bytes(b)
                hidden_count += 1
        return hidden_count

    def detach_node_collision(self, node_name: str) -> bool:
        """Detaches collision object from a named NiNode (e.g. solid b_Plate on WorkshopPressurePlate01)
        while preserving TriggerCylinder's phantom trigger collision untouched."""
        for i in range(self.num_blocks):
            if self.block_type(i) in ("NiNode", "BSFadeNode"):
                nd = self.parse_ninode(i)
                if nd["name"] == node_name and nd["collision"] != -1:
                    col_idx = nd["collision"]
                    nd["collision"] = -1
                    self.blocks[i] = self.serialize_ninode(nd, self.user_version2)
                    self.block_sizes[i] = len(self.blocks[i])
                    # Also clear target back-pointer on the detached bhkNPCollisionObject
                    if 0 <= col_idx < self.num_blocks and self.block_type(col_idx) == "bhkNPCollisionObject":
                        cb = bytearray(self.blocks[col_idx])
                        struct.pack_into("<i", cb, 0, -1)
                        self.blocks[col_idx] = bytes(cb)
                    return True
        return False

    def to_bytes(self) -> bytes:
        out = bytearray()
        out += self.header_str
        out += struct.pack("<IBIII", self.version, self.endian, self.user_version, len(self.blocks), self.user_version2)
        for es in self.export_strings:
            out += struct.pack("<B", len(es)) + es
        out += struct.pack("<H", len(self.block_types))
        for bt in self.block_types:
            b = bt.encode("latin1")
            out += struct.pack("<I", len(b)) + b
        out += struct.pack(f"<{len(self.block_type_indices)}H", *self.block_type_indices)
        out += struct.pack(f"<{len(self.block_sizes)}I", *self.block_sizes)
        out += struct.pack("<II", len(self.strings), self.max_string_len)
        for s in self.strings:
            b = s.encode("latin1")
            out += struct.pack("<I", len(b)) + b
        out += struct.pack("<I", len(self.groups))
        if self.groups:
            out += struct.pack(f"<{len(self.groups)}I", *self.groups)
        for blk in self.blocks:
            out += blk
        out += self.footer
        return bytes(out)


def inspect_nif(path: str):
    with open(path, "rb") as f:
        nif = NifFile(f.read())
    print(f"================ {path} ================")
    print(f"Version: {hex(nif.version)}, UserVer: {nif.user_version}, BS: {nif.user_version2}, Blocks: {nif.num_blocks}, Strings: {len(nif.strings)}, Roots: {nif.roots}")
    type_counts = {}
    for i in range(nif.num_blocks):
        t = nif.block_type(i)
        type_counts[t] = type_counts.get(t, 0) + 1
    print("Block types:", type_counts)

    # Root info
    root = nif.parse_ninode(nif.roots[0])
    print(f"Root [{nif.roots[0]}] ({nif.block_type(nif.roots[0])}): name={root['name']!r}, extras={root['extras']}, children={root['children']}, collision={root['collision']}")

    # Inspect NiNodes, ConnectPoints, and BSTriShape bounds
    overall_min = [1e9, 1e9, 1e9]
    overall_max = [-1e9, -1e9, -1e9]
    for i in range(nif.num_blocks):
        t = nif.block_type(i)
        if t in ("NiNode", "BSFadeNode") and i != nif.roots[0]:
            nd = nif.parse_ninode(i)
            print(f"  [{i}] {t}: name={nd['name']!r}, pos={tuple(round(v,2) for v in nd['translation'])}, children={nd['children']}")
        elif t == "BSConnectPoint::Parents":
            ename, pts = nif.parse_connect_points(i)
            print(f"  [{i}] BSConnectPoint::Parents ({ename!r}) [{len(pts)} points]:")
            for parent, name, pos_xyz, quat, sc in pts:
                print(f"      parent={parent!r} name={name!r} pos={tuple(round(v,2) for v in pos_xyz)} quat={tuple(round(v,3) for v in quat)}")
        elif t == "BSTriShape":
            sd = nif.parse_bstrishape_bounds(i)
            bb = sd["bbox"]
            if bb:
                for k in range(3):
                    overall_min[k] = min(overall_min[k], bb[0][k])
                    overall_max[k] = max(overall_max[k], bb[1][k])
                bb_str = f"min={tuple(round(v,1) for v in bb[0])} max={tuple(round(v,1) for v in bb[1])}"
            else:
                bb_str = "no-verts"
            print(f"  [{i}] BSTriShape: name={sd['name']!r} verts={sd['num_verts']} tris={sd['num_tris']} {bb_str}")

    if overall_min[0] < 1e8:
        print(f"OVERALL BBOX: X=[{overall_min[0]:.1f}, {overall_max[0]:.1f}] Y=[{overall_min[1]:.1f}, {overall_max[1]:.1f}] Z=[{overall_min[2]:.1f}, {overall_max[2]:.1f}]")


if __name__ == "__main__":
    for p in sys.argv[1:]:
        inspect_nif(p)
