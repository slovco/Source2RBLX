"""Compiled map reader (VBSP 17-21: HL2, CS:S, TF2, GMod, Portal, L4D, L4D2, CS:GO)."""
import lzma
import re
import struct

import numpy as np

from . import scene as sc
from .keyvalues import floats
from .vfs import Pak

ENTITIES, PLANES, TEXDATA, VERTICES, NODES, TEXINFO, FACES = 0, 1, 2, 3, 5, 6, 7
LEAVES, EDGES, SURFEDGES, MODELS, LEAFBRUSHES, BRUSHES, BRUSHSIDES = 10, 12, 13, 14, 17, 18, 19
DISPINFO, DISPVERTS, GAME, PAK, TEXSTRINGS, TEXTABLE, OVERLAYS, FACES_HDR = 26, 33, 35, 40, 43, 44, 45, 58

SURF_HIDDEN = 0x2 | 0x4 | 0x40 | 0x80 | 0x100 | 0x200  # sky, trigger, nodraw, hint, skip


def _inflate(data):
    if data[:4] != b"LZMA":
        return data
    size, packed = struct.unpack_from("<II", data, 4)
    dec = lzma.LZMADecompressor(lzma.FORMAT_ALONE)
    return dec.decompress(data[12:17] + struct.pack("<Q", size) + data[17:17 + packed], size)


_FACE = np.dtype([("plane", "<u2"), ("side", "u1"), ("node", "u1"), ("edge", "<i4"), ("edges", "<i2"),
                  ("tex", "<i2"), ("disp", "<i2"), ("fog", "<i2"), ("rest", "V40")])


class Bsp:
    def __init__(self, data):
        if data[:4] != b"VBSP":
            if data[:4] == b"IBSP" or struct.unpack_from("<i", data)[0] in (29, 30):
                raise ValueError("This is a Quake or Half-Life 1 map. Only Source engine maps are supported.")
            raise ValueError("This is not a Source engine .bsp file.")
        self.data = data
        self.version = struct.unpack_from("<i", data, 4)[0]
        if self.version > 21 or self.version < 17:
            raise ValueError("BSP version %d is not supported." % self.version)
        self.lumps = []
        rows = [struct.unpack_from("<iii", data, 8 + 16 * i) for i in range(64)]
        # Left 4 Dead 2 stores (version, offset, length) instead of (offset, length, version).
        swapped = self.version == 21 and all(0 <= a < 1036 for a, _, _ in rows)
        for a, b, c in rows:
            self.lumps.append((b, c, a) if swapped else (a, b, c))

    def lump(self, i):
        off, length, _ = self.lumps[i]
        return _inflate(self.data[off:off + length])

    def array(self, i, dtype, width=None):
        raw = self.lump(i)
        dt = np.dtype(dtype)
        arr = np.frombuffer(raw, dt, len(raw) // dt.itemsize)
        return arr[: len(arr) // width * width].reshape(-1, width) if width else arr

    def game_lump(self, name):
        off, length, _ = self.lumps[GAME]
        if length < 4:
            return None, 0
        head = self.data[off:off + length]
        count = struct.unpack_from("<i", head)[0]
        rows = [struct.unpack_from("<4sHHii", head, 4 + 16 * i) for i in range(count)]
        for tag, flags, version, start, size in rows:
            if tag[::-1] != name:
                continue
            if not (0 <= start < len(self.data)):
                return None, 0
            if self.data[start:start + 4] == b"LZMA":
                return _inflate(self.data[start:]), version
            return self.data[start:start + size], version
        return None, 0


def parse_entities(text):
    out = []
    for block in re.findall(r"\{(.*?)\n\s*\}", text, re.S):
        ent = {}
        for k, v in re.findall(r'"([^"\n]*)"\s+"([^"]*)"', block):
            ent.setdefault(k.lower(), v)
        out.append(ent)
    return out


def _static_props(bsp, scene):
    raw, version = bsp.game_lump(b"sprp")
    if not raw:
        return
    pos = 4 + struct.unpack_from("<i", raw)[0] * 128
    names = [raw[4 + 128 * i:4 + 128 * (i + 1)].split(b"\0")[0].decode("utf-8", "replace")
             for i in range((pos - 4) // 128)]
    pos += 4 + struct.unpack_from("<i", raw, pos)[0] * 2
    count = struct.unpack_from("<i", raw, pos)[0]
    pos += 4
    if count <= 0:
        return
    # The record size differs between games that share a version number, so measure it.
    size = (len(raw) - pos) // count
    if size < 56:
        scene.warnings.append("Static props use an unknown layout (version %d) and were skipped." % version)
        return
    for i in range(count):
        base = pos + size * i
        px, py, pz, ax, ay, az, kind = struct.unpack_from("<6fH", raw, base)
        solid = raw[base + 30]
        skin = struct.unpack_from("<i", raw, base + 32)[0]
        scale = 1.0
        if version >= 11 and size >= 76:
            s = struct.unpack_from("<f", raw, base + size - 4)[0]
            if 0.01 <= s <= 100:
                scale = s
        if kind < len(names) and all(abs(v) < 70000 for v in (px, py, pz)):
            scene.props.append(sc.Prop(names[kind], (px, py, pz), (ax, ay, az), skin, solid, scale))


def _overlays(bsp, scene, texinfo, texname):
    raw = bsp.lump(OVERLAYS)
    if len(raw) % 352:
        return
    for i in range(len(raw) // 352):
        base = 352 * i
        tex = struct.unpack_from("<h", raw, base + 4)[0]
        v = np.array(struct.unpack_from("<22f", raw, base + 264), float)
        u, w, pts, origin, normal = v[0:2], v[2:4], v[4:16].reshape(4, 3), v[16:19], v[19:22]
        if not 0 <= tex < len(texinfo) or np.linalg.norm(normal) < 0.5:
            continue
        ax = pts[:3, 2]
        if np.linalg.norm(ax) < 0.5:
            continue
        ay = np.cross(normal, ax)
        if pts[3, 2] == 1:
            ay = -ay
        verts = np.array([origin + ax * p[0] + ay * p[1] for p in pts]) + normal * 0.6
        uvs = np.array([(u[0], w[0]), (u[0], w[1]), (u[1], w[1]), (u[1], w[0])])
        tris = sc.fan(4)
        if np.cross(verts[1] - verts[0], verts[2] - verts[0]) @ normal < 0:
            tris = tris[:, ::-1]
        scene.faces.append(sc.Face(texname(tex), verts, uvs, np.repeat(normal[None], 4, 0), tris, kind="overlay"))


def load(data, log=print):
    bsp = Bsp(data)
    scene = sc.Scene()
    log("BSP version %d" % bsp.version)
    scene.pak = Pak(bsp.lump(PAK))
    scene.entities = parse_entities(bsp.lump(ENTITIES).decode("utf-8", "replace")) or [{}]

    planes = bsp.array(PLANES, "<f4", 5).astype(np.float64)
    verts = bsp.array(VERTICES, "<f4", 3).astype(np.float64)
    edges = bsp.array(EDGES, "<u2", 2)
    surfedges = bsp.array(SURFEDGES, "<i4")
    texinfo_raw = bsp.lump(TEXINFO)
    texinfo = [struct.unpack_from("<16fii", texinfo_raw, 72 * i) for i in range(len(texinfo_raw) // 72)]
    texdata_raw = bsp.lump(TEXDATA)
    texdata = [struct.unpack_from("<3f5i", texdata_raw, 32 * i) for i in range(len(texdata_raw) // 32)]
    strings, table = bsp.lump(TEXSTRINGS), bsp.array(TEXTABLE, "<i4")
    names = []
    for off in table:
        end = strings.find(b"\0", off)
        names.append(strings[off:end].decode("utf-8", "replace").replace("\\", "/").lower())
    for t in texdata:
        scene.fallback[names[t[3]]] = tuple(min(1.0, max(0.0, c)) ** (1 / 2.2) for c in t[:3])

    def texname(i):
        return names[texdata[texinfo[i][17]][3]]

    faces = bsp.array(FACES, _FACE)
    if not len(faces):
        faces = bsp.array(FACES_HDR, _FACE)
    models_raw = bsp.lump(MODELS)
    models = [struct.unpack_from("<9f3i", models_raw, 48 * i) for i in range(len(models_raw) // 48)]

    # Brush entity number -> entity index, with its placement.
    owner = {0: 0}
    place = {0: (np.eye(3), np.zeros(3))}
    rules = {0: (True, True)}
    for i, ent in enumerate(scene.entities):
        m = re.fullmatch(r"\*(\d+)", ent.get("model", ""))
        if m and int(m.group(1)) < len(models):
            num = int(m.group(1))
            owner[num] = i
            place[num] = (sc.rotation(floats(ent.get("angles", ""), 3)), np.array(floats(ent.get("origin", ""), 3)))
            rules[num] = sc.entity_rules(ent)

    # Surfaces
    disp_raw = bsp.lump(DISPINFO)
    disp_verts = bsp.array(DISPVERTS, "<f4", 5).astype(np.float64)
    for num, model in enumerate(models):
        draw, _ = rules.get(num, (False, False))
        if not draw:
            continue
        rot, org = place[num]
        for f in faces[model[10]:model[10] + model[11]]:
            if f["tex"] < 0 or f["edges"] < 3:
                continue
            ti = texinfo[f["tex"]]
            if ti[16] & SURF_HIDDEN and f["disp"] < 0:
                continue
            se = surfedges[f["edge"]:f["edge"] + f["edges"]]
            idx = [edges[s][0] if s >= 0 else edges[-s][1] for s in se]
            pts = verts[idx]
            td = texdata[ti[17]]
            w, h = max(1, td[4]), max(1, td[5])
            uvs = np.stack([(pts @ np.array(ti[0:3]) + ti[3]) / w, (pts @ np.array(ti[4:7]) + ti[7]) / h], axis=1)
            name = names[td[3]]
            if f["disp"] >= 0:
                base = 176 * int(f["disp"])
                sx, sy, sz, first = struct.unpack_from("<3fi", disp_raw, base)
                power = struct.unpack_from("<i", disp_raw, base + 20)[0]
                if len(pts) != 4 or not 1 <= power <= 4:
                    continue
                count = ((1 << power) + 1) ** 2
                dv = disp_verts[first:first + count]
                if len(dv) < count:
                    continue
                parts, grid = sc.displacement(pts, np.array([sx, sy, sz]), power, dv[:, :3], dv[:, 3], dv[:, 4], uvs,
                                              name, True)
                scene.faces += parts
                scene.disps.append(grid)
                continue
            normal = planes[f["plane"]][:3]  # already points outward; "side" only repeats that
            # Trust the plane, not the winding, so that no face ends up inside out.
            area = np.cross(pts - pts[0], np.roll(pts, -1, axis=0) - pts[0]).sum(axis=0)
            tris = sc.fan(len(pts))
            if area @ normal < 0:
                tris = tris[:, ::-1]
            world = pts @ rot.T + org
            face = sc.Face(name, world, uvs, np.repeat((rot @ normal)[None], len(pts), 0), tris, owner[num])
            gu, gv = rot @ np.array(ti[0:3]) / w, rot @ np.array(ti[4:7]) / h
            face.mapping = (gu, ti[3] / w - gu @ org, gv, ti[7] / h - gv @ org)
            scene.faces.append(face)
    _overlays(bsp, scene, texinfo, texname)

    # Solid brushes, reached through each model's own part of the tree
    nodes = bsp.array(NODES, "<i4", 8)
    leaf_size = 56 if bsp.version <= 19 and bsp.lumps[LEAVES][2] == 0 else 32
    leaves_raw = bsp.lump(LEAVES)
    leaf_brushes = bsp.array(LEAFBRUSHES, "<u2")
    brushes = bsp.array(BRUSHES, "<i4", 3)
    sides = bsp.array(BRUSHSIDES, "<u2", 4)
    done = {}
    for num, model in enumerate(models):
        if num and num not in rules:
            continue
        ids, todo, seen = set(), [model[9]], set()
        while todo:
            n = todo.pop()
            if n >= 0:
                if n not in seen and n < len(nodes):
                    seen.add(n)
                    todo += [int(nodes[n][1]), int(nodes[n][2])]
            else:
                base = (-1 - n) * leaf_size
                if base + leaf_size <= len(leaves_raw):
                    fb, nb = struct.unpack_from("<HH", leaves_raw, base + 24)
                    ids.update(int(b) for b in leaf_brushes[fb:fb + nb])
        for b in sorted(ids):
            if b not in done and b < len(brushes):
                done[b] = num
    cls_water = {n for n, i in owner.items() if n and "water" in scene.entities[i].get("classname", "").lower()}
    for b, num in done.items():
        first, count, contents = (int(x) for x in brushes[b])
        solid = rules.get(num, (False, False))[1]
        if contents & (sc.CONTENTS_WATER | sc.CONTENTS_SLIME) or num in cls_water:
            role = "water"
            if num and num not in cls_water:
                continue
        elif contents & (sc.CONTENTS_SOLID | sc.CONTENTS_WINDOW | sc.CONTENTS_GRATE):
            role = "solid"
        elif contents & sc.CONTENTS_PLAYERCLIP:
            role = "clip"
        else:
            continue
        if role != "water" and not solid:
            continue
        rows = sides[first:first + count]
        pl = [(planes[p][:3], planes[p][3]) for p, _, _, bevel in rows if not bevel & 0xFF]
        flags = [texinfo[np.int16(t)][16] if 0 <= np.int16(t) < len(texinfo) else 0 for _, t, _, _ in rows]
        if role == "solid" and flags and all(f & 0x6 for f in flags):
            role = "clip"  # an all-sky brush blocks players but not bullets
        rot, org = place[num]
        polys = [(rot @ n, p @ rot.T + org) for (n, _), p in zip(pl, sc.brush_polygons(pl)) if p is not None]
        if len(polys) >= 4:
            scene.brushes.append(sc.Brush(polys, role, owner[num]))

    _static_props(bsp, scene)
    sc.props_from_entities(scene, include_static=False)

    # The miniature 3D skybox room is the BSP area that holds sky_camera.
    cam = next((e for e in scene.entities if e.get("classname") == "sky_camera"), None)
    if cam and len(nodes):
        p, n = np.array(floats(cam.get("origin", ""), 3)), 0
        while n >= 0:
            pl = planes[nodes[n][0]]
            n = int(nodes[n][1] if p @ pl[:3] >= pl[3] else nodes[n][2])
        count = len(leaves_raw) // leaf_size
        info = np.array([struct.unpack_from("<hh6h", leaves_raw, leaf_size * i + 4) for i in range(count)])
        area = info[:, 1] & 0x1FF
        mine = info[(area == area[-1 - n]) & (info[:, 0] >= 0)]
        if len(mine) and area[-1 - n] != 0:
            scene.sky_box = (mine[:, 2:5].min(axis=0).astype(float), mine[:, 5:8].max(axis=0).astype(float))
    return scene

