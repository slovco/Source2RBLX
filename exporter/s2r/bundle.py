"""Builds meshes from a scene and writes the .s2r bundle that the Studio plugin reads."""
import hashlib
import json
import math
import os
import struct

import numpy as np

from . import __version__, bsp, colliders, materials, models, parts, vfs, vmf
from .keyvalues import floats
from .scene import Face, fan, rotation, split_blend

try:
    from compression import zstd as _zstd  # Python 3.14+

    def compress(data):
        return _zstd.compress(data, 9)
except ImportError:
    import zstandard

    def compress(data):
        return zstandard.ZstdCompressor(level=9).compress(data)

AXES = np.array([[1, 0, 0], [0, 0, 1], [0, -1, 0]], float)  # Source (x, y, z) -> Roblox (x, z, -y)
MAX_TRIS = 10000          # Roblox allows 20,000 triangles and 60,000 vertices in one mesh
PART_LIMIT = 90 * 1000 * 1000  # Studio refuses to open files over 100 MB


class Options:
    scale = 0.075           # studs per Source unit: a 72 unit player becomes 5.4 studs
    texture_size = 1024
    mesh_extent = 200.0     # largest world mesh, in studs
    use_parts = True        # build simple brushes from Parts and WedgeParts
    sky = "scale"           # scale, skip
    colliders = True
    clips = True
    collision_tolerance = 0.35  # studs that collision may differ from the visible shape
    props = True
    lights = True
    water = True
    blend_budget = 40       # ground patches that may get their own blended texture
    normals = True          # normal maps roughly double the number of texture uploads


class Bundle:
    def __init__(self):
        self.blobs = []
        self.index = {}

    def add(self, data):
        digest = hashlib.sha1(data).hexdigest()
        if digest not in self.index:
            self.index[digest] = len(self.blobs)
            self.blobs.append((compress(data), len(data), digest))
        return self.index[digest]

    def write(self, path, meta, limit=PART_LIMIT):
        """Write one or more parts. Returns the file names."""
        groups, size = [[]], 0
        for i, (packed, _, _) in enumerate(self.blobs):
            if size + len(packed) > limit and groups[-1]:
                groups.append([])
                size = 0
            groups[-1].append(i)
            size += len(packed)
        meta["blobs"] = [None] * len(self.blobs)
        for part, ids in enumerate(groups):
            off = 0
            for i in ids:
                packed, raw, digest = self.blobs[i]
                meta["blobs"][i] = [part, off, len(packed), raw, digest[:16]]
                off += len(packed)
        text = json.dumps(meta, separators=(",", ":")).encode()
        packed_meta = compress(text)
        ident = hashlib.sha1(text).digest()[:16]
        stem = path[:-4] if path.lower().endswith(".s2r") else path
        names = []
        for part, ids in enumerate(groups):
            name = stem + (".s2r" if len(groups) == 1 else "_part%d.s2r" % (part + 1))
            head = packed_meta if part == 0 else b""
            with open(name, "wb") as f:
                f.write(b"S2RB" + struct.pack("<III", 2, part, len(groups)) + ident)
                f.write(struct.pack("<II", len(head), len(text) if part == 0 else 0) + head)
                for i in ids:
                    f.write(self.blobs[i][0])
            names.append(name)
        return names


def _split_large(pos, nrm, uv, limit):
    """Cut triangles (m, 3, k) until none is wider than the limit."""
    while True:
        extent = pos.max(axis=1) - pos.min(axis=1)
        big = extent.max(axis=1) > limit
        if not big.any():
            return pos, nrm, uv
        p, n, t = pos[big], nrm[big], uv[big]
        lengths = np.linalg.norm(p - np.roll(p, -1, axis=1), axis=2)
        k = lengths.argmax(axis=1)
        rows = np.arange(len(p))
        a, b, c = k, (k + 1) % 3, (k + 2) % 3
        out = []
        for v in (p, n, t):
            va, vb, vc = v[rows, a], v[rows, b], v[rows, c]
            mid = (va + vb) / 2
            out.append(np.concatenate([np.stack([va, mid, vc], 1), np.stack([mid, vb, vc], 1)]))
        pos = np.concatenate([pos[~big], out[0]])
        nrm = np.concatenate([nrm[~big], out[1]])
        uv = np.concatenate([uv[~big], out[2]])


def _cells(pos, limit):
    """Split triangles into groups that respect the size and triangle limits."""
    todo, done = [np.arange(len(pos))], []
    while todo:
        ids = todo.pop()
        p = pos[ids]
        lo, hi = p.min(axis=(0, 1)), p.max(axis=(0, 1))
        size = hi - lo
        if len(ids) <= MAX_TRIS and size.max() <= limit:
            done.append(ids)
            continue
        centers = p.mean(axis=1)
        axis = int(np.argmax(centers.max(axis=0) - centers.min(axis=0)))
        order = np.argsort(centers[:, axis], kind="stable")
        if len(ids) == 1:
            done.append(ids)
            continue
        half = len(ids) // 2
        todo += [ids[order[:half]], ids[order[half:]]]
    return done


def _mesh_blob(pos, nrm, uv):
    """Weld corners and pack. Returns (bytes, center, size, triangles) or None."""
    area = np.linalg.norm(np.cross(pos[:, 1] - pos[:, 0], pos[:, 2] - pos[:, 0]), axis=1)
    keep = area > 1e-7
    if not keep.any():
        return None
    pos, nrm, uv = pos[keep], nrm[keep], uv[keep]
    lo, hi = pos.min(axis=(0, 1)), pos.max(axis=(0, 1))
    center = (lo + hi) / 2
    rows = np.concatenate([(pos - center).reshape(-1, 3), nrm.reshape(-1, 3), uv.reshape(-1, 2)], axis=1)
    key = np.round(rows * np.array([1e4] * 3 + [1e3] * 3 + [1e4] * 2)).astype(np.int64)
    _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    v = rows[first].astype("<f4")
    idx = inv.reshape(-1).astype("<u4")
    data = struct.pack("<II", len(v), len(idx) // 3) + v[:, :3].tobytes() + v[:, 3:6].tobytes() + \
        v[:, 6:8].tobytes() + idx.tobytes()
    return data, center, hi - lo, len(idx) // 3


def _painted_sky(ent, side, stars=None):
    """Garry's Mod env_skypaint: a gradient from the horizon to the top."""
    size = 256 if stars is None else 1024
    t = np.linspace(-1, 1, size)
    a, b = np.meshgrid(t, -t)
    one = np.ones_like(a)
    x, y, z = {"up": (a, b, one), "dn": (a, b, -one)}.get(side, (one, a, b))
    up = z / np.sqrt(x * x + y * y + z * z)
    get = lambda k, d: np.array((floats(ent.get(k, "")) or d))
    top, low, dusk = get("topcolor", [0.2, 0.5, 1.0]), get("bottomcolor", [0.8, 1.0, 1.0]), get("duskcolor", [1.0, 0.2, 0.0])
    bias, amount, width = get("fadebias", [1.0])[0], get("duskintensity", [1.0])[0], get("duskscale", [1.0])[0]
    k = np.clip(up, 0, 1)[..., None] ** max(0.05, bias)
    color = low[:3] * (1 - k) + top[:3] * k
    glow = np.clip(1 - np.abs(up) / max(0.01, width), 0, 1)[..., None] ** 2 * min(1.0, amount) * 0.5
    color = color * (1 - glow) + dusk[:3] * glow
    if stars is not None:
        level = np.clip(up, 0.02, 1)
        spread = np.sqrt(x * x + y * y + z * z) * level * 4
        zoom = get("starscale", [1.0])[0] * 0.5
        h, w = stars.shape[:2]
        px = stars[(y / spread * zoom * h).astype(int) % h, (x / spread * zoom * w).astype(int) % w] / 255.0
        show = np.clip((up - 0.02) * 4, 0, 1)[..., None] * min(1.0, get("starfade", [1.0])[0])
        color = color + px[..., :3] * px[..., 3:] * show
    out = np.full((size, size, 4), 255, np.uint8)
    out[..., :3] = np.clip(color, 0, 1) * 255
    return out


def _q(value):
    return round(float(value), 4)


def _r(values, digits=4):
    return [round(float(v), digits) for v in values]


class Exporter:
    def __init__(self, options, log=print, progress=None):
        self.o = options
        self.log = log
        self.progress = progress or (lambda f: None)
        self.fs = vfs.FileSystem(log)
        self.lib = materials.MaterialLibrary(self.fs, log)
        self.bundle = Bundle()
        self.textures, self.texture_ids, self.pixels = [], {}, []
        self.mats, self.mat_ids = [], {}
        self.meshes, self.mesh_ids = [], {}
        self.missing_textures, self.missing_models = set(), {}

    # materials ---------------------------------------------------------------

    def _picture_size(self, mat):
        img = self.lib.picture(mat, max_size=4096)
        return (img.shape[1], img.shape[0]) if img is not None else (512, 512)

    def _texture(self, name, img):
        h, w = img.shape[:2]
        limit = self.o.texture_size
        if max(w, h) > limit:
            from PIL import Image
            f = limit / max(w, h)
            img = np.asarray(Image.fromarray(img, "RGBA").resize((max(1, int(w * f)), max(1, int(h * f)))))
            h, w = img.shape[:2]
        blob = self.bundle.add(img.tobytes())
        if (blob, w) not in self.texture_ids:
            self.texture_ids[(blob, w)] = len(self.textures)
            self.textures.append({"name": name, "w": w, "h": h, "blob": blob})
            self.pixels.append(img)
        return self.texture_ids[(blob, w)]

    def material(self, name):
        if name in self.mat_ids:
            return self.mat_ids[name]
        plain, _, second = name.partition("|")
        mat = self.lib.get(plain)
        row = {"name": name.replace("|2", " (second layer)"), "mode": "opaque", "opacity": round(mat.opacity, 3),
               "double": mat.double}
        img = self.lib.picture(mat, second=bool(second), max_size=self.o.texture_size)
        if img is None:
            self.missing_textures.add(plain)
            if mat.mode != "opaque":
                row["opacity"] = 0.1  # better nearly invisible than a solid slab
            row["color"] = _r(self.scene.fallback.get(plain, (0.6, 0.6, 0.6)), 3)
        else:
            if mat.mode != "opaque":
                if mat.mode == "cutout":
                    img[:, :, 3] = np.where(img[:, :, 3] >= 128, 255, 0)
                if img[:, :, 3].min() < 250:
                    row["mode"] = "alpha"
                    if mat.mode != "cutout":  # fully opaque parts get hard edges instead of soft ones
                        row["opacity"] = min(row["opacity"], 0.98)
            row["color"] = _r(img[:, :, :3].reshape(-1, 3).mean(axis=0) / 255, 3)
            row["texture"] = self._texture(mat.base2 if second and mat.base2 else mat.base, img)
            normal = self.lib.normal_map(mat, self.o.texture_size) if self.o.normals and not second else None
            if normal is not None:
                row["normal"] = self._texture(mat.bump + " (normal map)", normal)
        self.mat_ids[name] = len(self.mats)
        self.mats.append(row)
        return self.mat_ids[name]

    def mirrored(self, index):
        """Roblox cannot mirror a picture on a part, so mirrored walls use a flipped copy."""
        row = self.mats[index]
        if "texture" in row and "flip" not in row:
            tex = self.textures[row["texture"]]
            img = self.pixels[row["texture"]][:, ::-1].copy()
            row["flip"] = self._texture(tex["name"] + " (mirrored)", img)
            if "normal" in row:
                img = self.pixels[row["normal"]][:, ::-1].copy()
                img[:, :, 0] = 255 - img[:, :, 0]
                row["normal_flip"] = self._texture(self.textures[row["normal"]]["name"] + " (mirrored)", img)

    def build_parts(self):
        """Replace simple brushes by textured parts. Faces they cover leave the mesh list."""
        s, scene = self.o.scale, self.scene
        rows, sides, side_ids, taken = [], [], {}, set()
        self.part_brushes = set()
        if not self.o.use_parts or not self.o.colliders:
            return rows
        index = {}
        flat = []
        for k, f in enumerate(scene.faces):
            if f.kind != "brush" or f.mapping is None or (f.entity == 0 and self._in_sky(f.verts.mean(axis=0))):
                continue
            mat = self.lib.get(f.material)
            if mat.hidden or mat.water or f.material.startswith("tools/"):
                continue
            n = AXES @ f.normals[0]
            poly = f.verts @ AXES.T * s
            if np.cross(poly[1:-1] - poly[0], poly[2:] - poly[0]).sum(axis=0) @ n < 0:
                poly = poly[::-1]
            flat.append((k, n, poly))
            dist = float(poly[0] @ n)
            index.setdefault((f.entity, tuple(np.round(n, 2) + 0.0), round(dist * 5)), []).append(len(flat) - 1)
        covered = np.zeros(len(flat))
        pieces = []
        for b_id, b in enumerate(scene.brushes):
            if b.role != "solid" or self._in_sky(np.mean([p.mean(axis=0) for _, p in b.polys], axis=0)):
                continue
            polys = [(AXES @ n, colliders._simplify(p @ AXES.T * s)) for n, p in b.polys]
            found, hits = [], []
            for n, p in polys:
                dist, best, share = float(p[0] @ n), None, {}
                for step in (-1, 0, 1):
                    for i in index.get((b.entity, tuple(np.round(n, 2) + 0.0), round(dist * 5) + step), ()):
                        _, fn, poly = flat[i]
                        if fn @ n > 0.9999 and abs(poly[0] @ n - dist) < 0.02:
                            a = parts.overlap(poly, p, n)
                            if a > 1e-3:
                                share[i] = a
                if share:
                    best = max(share, key=share.get)
                    face = scene.faces[flat[best][0]]
                    gu, cu, gv, cv = face.mapping
                    key = (face.material, tuple(np.round(gu, 6)), round(cu % 1, 3), tuple(np.round(gv, 6)), round(cv % 1, 3))
                    if key not in side_ids:
                        side_ids[key] = len(sides)
                        sides.append((face.material, (AXES @ gu / s, cu, AXES @ gv / s, cv)))
                    found.append((n, side_ids[key], dist))
                    hits.append(share)
            if not found:
                continue
            made = parts.decompose(polys)
            if not made:
                continue
            ok = True
            for piece in made:
                piece["group"], piece["sides"] = b.entity, []
                for name in parts.FACES:
                    frame = parts.face_frame(piece, name)
                    if frame is None:
                        continue
                    side = next((i for n, i, d in found if n @ frame[0] > 0.9999 and abs(frame[3] @ n - d) < 0.02), None)
                    if side is None:
                        continue
                    if parts.picture_layout(frame, sides[side][1], float(piece["size"].max())) is None:
                        ok = False
                    piece["sides"].append((frame[0], side))
                if (piece["size"] > 2048).any() or (piece["size"] < 0.05).any():
                    ok = False
            if not ok:
                continue
            self.part_brushes.add(b_id)
            pieces += made
            for share in hits:
                for i, a in share.items():
                    covered[i] += a
        before = len(pieces)
        pieces = parts.merge(pieces)
        for (k, _, poly), a in zip(flat, covered):
            if a >= parts.area(poly) * 0.98:
                taken.add(k)
        scene.faces = [f for k, f in enumerate(scene.faces) if k not in taken]
        textured = 0
        for piece in pieces:
            faces, colors, clear = [], [], False
            for normal, side in piece["sides"]:
                name = next((k for k in parts.FACES if (f := parts.face_frame(piece, k)) is not None and
                             f[0] @ normal > 0.9999), None)
                if name is None:
                    continue
                frame = parts.face_frame(piece, name)
                layout = parts.picture_layout(frame, sides[side][1], float(piece["size"].max()))
                mat = self.material(sides[side][0])
                info = self.mats[mat]
                colors.append(mat)
                clear = clear or info["mode"] == "alpha" or info["opacity"] < 1
                if layout is None or "texture" not in info:
                    continue
                tu, tv, ou, ov, rot, flip = layout
                if flip:
                    self.mirrored(mat)
                faces.append([name, mat, _q(tu), _q(tv), _q(ou), _q(ov), rot, int(flip)])
                textured += 1
            rows.append([piece["kind"], piece["group"], _r(piece["c"]), _r(piece["axes"].reshape(-1), 6),
                         _r(piece["size"]), colors[0] if colors else -1, int(clear), faces])
        self.log("Parts: %d of %d brushes became %d parts (%d before merging), %d faces textured" % (
            len(self.part_brushes), sum(b.role == "solid" for b in scene.brushes), len(rows), before, textured))
        return rows

    # meshes ------------------------------------------------------------------

    def add_mesh(self, pos, nrm, uv, name):
        made = _mesh_blob(pos, nrm, uv)
        if made is None:
            return None
        data, center, size, tris = made
        blob = self.bundle.add(data)
        if blob not in self.mesh_ids:
            self.mesh_ids[blob] = len(self.meshes)
            self.meshes.append({"name": name, "blob": blob, "size": _r(np.maximum(size, 0.001)), "tris": tris})
        return self.mesh_ids[blob], center

    def _merge_static(self):
        """Unnamed brush entities never move, so they join the world and save uploads."""
        still = ("func_brush", "func_illusionary", "func_wall", "func_lod", "func_respawnroomvisualizer")
        fixed = {i for i, e in enumerate(self.scene.entities) if e.get("classname", "").lower() in still and
                 not e.get("targetname") and not e.get("parentname")}
        for item in self.scene.faces + self.scene.brushes:
            if item.entity in fixed:
                item.entity = 0

    def _in_sky(self, p):
        box = self.scene.sky_box
        return box is not None and bool((p >= box[0] - 1).all() and (p <= box[1] + 1).all())

    def _bake_blends(self):
        """Blended ground: the largest patches get a baked picture, the rest a hard edge."""
        mixed = [f for f in self.scene.faces if f.alphas is not None]
        if not mixed:
            return
        size = {id(f): float(np.ptp(f.verts, axis=0).max()) for f in mixed}
        mixed.sort(key=lambda f: -size[id(f)])
        extra, baked = [], 0
        for f in mixed:
            side = int(round(math.sqrt(len(f.alphas))))
            img = None
            if baked < self.o.blend_budget and not self._in_sky(f.verts.mean(axis=0)):
                pixels = min(self.o.texture_size, 1024 if size[id(f)] * self.o.scale > 20 else 512)
                img = self.lib.blend_picture(self.lib.get(f.material), f.uvs.reshape(side, side, 2),
                                             f.alphas.reshape(side, side), pixels)
            if img is None:
                extra += split_blend(f)
                f.material = None
                continue
            baked += 1
            t = np.linspace(0.5 / pixels, 1 - 0.5 / pixels, side)
            f.uvs = np.stack(np.meshgrid(t, t), axis=-1).reshape(-1, 2)
            name = "%s (blend %d)" % (f.material, baked)
            self.mat_ids[name] = len(self.mats)
            self.mats.append({"name": name, "mode": "opaque", "opacity": 1, "double": False,
                              "texture": self._texture(name, img)})
            f.material = name
        self.scene.faces = [f for f in self.scene.faces if f.material] + extra
        self.log("Blended ground: %d patches baked, %d simplified" % (baked, len(mixed) - baked))

    def world(self):
        s, o, scene = self.o.scale, self.o, self.scene
        cam = next((e for e in scene.entities if e.get("classname") == "sky_camera"), {})
        self.cam_origin = np.array(floats(cam.get("origin", ""), 3))
        self.cam_scale = (floats(cam.get("scale", "16")) or [16.0])[0] or 16.0
        self._bake_blends()
        groups = {}
        for number, f in enumerate(scene.faces):
            plain = f.material.partition("|")[0]
            mat = self.lib.get(plain)
            if mat.hidden or f.material.startswith("tools/") and not f.material.startswith("tools/toolsblack"):
                continue
            if mat.water and o.water:
                continue
            sky = f.entity == 0 and self._in_sky(f.verts.mean(axis=0))
            if sky and o.sky == "skip":
                continue
            verts = (f.verts - self.cam_origin) * self.cam_scale if sky else f.verts
            uv = f.uvs - np.floor(f.uvs.min(axis=0) + 1e-6)
            section = "sky" if sky else "world"
            groups.setdefault((section, f.entity, f.material, number if f.kind == "overlay" else -1), []).append(
                ((verts @ AXES.T * s)[f.tris], (f.normals @ AXES.T)[f.tris], uv[f.tris]))
        rows = []
        for (section, entity, name, _), items in sorted(groups.items()):
            pos, nrm, uv = (np.concatenate([i[k] for i in items]) for k in range(3))
            limit = 2000.0 if section == "sky" else o.mesh_extent
            pos, nrm, uv = _split_large(pos, nrm, uv, max(limit, 200.0) * 0.9)
            mat = self.material(name)
            for ids in _cells(pos, limit):
                made = self.add_mesh(pos[ids], nrm[ids], uv[ids], name.replace("|2", "_b"))
                if made:
                    rows.append({"mesh": made[0], "mat": mat, "pos": _r(made[1]), "in": section, "ent": entity})
        return rows

    def model(self, path, skin):
        key = (vfs.norm(path), skin)
        if key in self.model_ids:
            return self.model_ids[key]
        self.model_ids[key] = None
        if key[0] not in self.loaded:
            try:
                self.loaded[key[0]] = models.load(self.fs, path)
                if self.loaded[key[0]] is None:
                    self.missing_models[key[0]] = "file not found"
            except (ValueError, struct.error, IndexError) as err:
                self.loaded[key[0]] = None
                self.missing_models[key[0]] = str(err)
        m = self.loaded[key[0]]
        if m is None or not m.meshes:
            return None
        refs = m.skins[skin] if 0 <= skin < len(m.skins) else m.skins[0]
        by_mat = {}
        for mesh in m.meshes:
            tex = refs[mesh.material] if mesh.material < len(refs) else mesh.material
            names = m.textures[tex] if 0 <= tex < len(m.textures) else ["missing"]
            name = next((n for n in names if self.lib.get(n).found), names[0])
            by_mat.setdefault(name, []).append(mesh)
        parts, s = [], self.o.scale
        for name, meshes in by_mat.items():
            if self.lib.get(name).hidden:
                continue
            # Model triangles are wound clockwise in Source, so turn them around.
            pos = np.concatenate([(x.pos @ AXES.T * s)[x.tris[:, ::-1]] for x in meshes])
            nrm = np.concatenate([(x.normal @ AXES.T)[x.tris[:, ::-1]] for x in meshes])
            uv = np.concatenate([x.uv[x.tris[:, ::-1]] for x in meshes])
            for ids in _cells(pos, 2000.0):
                made = self.add_mesh(pos[ids], nrm[ids], uv[ids], os.path.basename(key[0])[:-4])
                if made:
                    parts.append([made[0], self.material(name)] + _r(made[1]))
        if not parts:
            return None
        self.model_ids[key] = len(self.model_rows)
        self.model_rows.append({"name": key[0], "skin": skin, "parts": parts, "convex": m.convexes})
        return self.model_ids[key]

    def props(self):
        self.model_ids, self.loaded, self.model_rows = {}, {}, []
        rows = []
        for i, p in enumerate(self.scene.props if self.o.props else []):
            sky = self._in_sky(p.origin)
            if sky and self.o.sky == "skip":
                continue
            idx = self.model(p.model, p.skin)
            if idx is None:
                continue
            origin = (p.origin - self.cam_origin) * self.cam_scale if sky else p.origin
            scale = p.scale * (self.cam_scale if sky else 1)
            rot = AXES @ rotation(p.angles) @ AXES.T
            convex = self.model_rows[idx]["convex"]
            hit = "none" if sky or p.solid == 0 or convex == 0 else "box" if p.solid in (2, 3) else \
                "hull" if convex == 1 else "precise"
            rows.append({"model": idx, "pos": _r(AXES @ origin * self.o.scale), "rot": _r(rot.reshape(-1), 6),
                         "scale": round(scale, 5), "hit": hit, "in": "sky" if sky else "world",
                         "name": p.name, "kind": p.kind})
            if i % 50 == 0:
                self.progress(0.35 + 0.4 * i / len(self.scene.props))
        return rows

    def shapes(self):
        """Collision parts and water volumes, as rows of 18 floats."""
        out, water = [], []
        s = self.o.scale
        for b_id, b in enumerate(self.scene.brushes):
            if b_id in self.part_brushes:
                continue
            center = np.mean([p.mean(axis=0) for _, p in b.polys], axis=0)
            if self._in_sky(center) or b.role == "clip" and not self.o.clips:
                continue
            polys = [(AXES @ n, p @ AXES.T * s) for n, p in b.polys]
            if b.role == "water":
                _, c, _, size = colliders.block(polys)
                water.append(_r(c) + _r(size))
            elif self.o.colliders:
                flag = 1 if b.role == "clip" else 0
                out += [(sh, flag, b.entity) for sh in colliders.brush(polys, tolerance=self.o.collision_tolerance)]
        if self.o.colliders:
            for g in self.scene.disps:
                if self._in_sky(g.points.reshape(-1, 3).mean(axis=0)):
                    continue
                out += [(sh, 0, 0) for sh in colliders.grid(g.points @ AXES.T * s, AXES @ g.up,
                                                            self.o.collision_tolerance)]
        table = np.zeros((len(out), 18), "<f4")
        for i, ((kind, c, axes, size), flag, ent) in enumerate(out):
            table[i] = np.concatenate([[kind, flag, ent], c, axes.reshape(-1), size])
        return table, water if self.o.water else []

    def lights(self):
        lamps, sun, spawns = [], None, []
        for e in self.scene.entities:
            cls = e.get("classname", "").lower()
            pos = np.array(floats(e.get("origin", ""), 3))
            if cls.startswith("info_player_") and len(spawns) < 16 and not self._in_sky(pos):
                spawns.append(_r(AXES @ pos * self.o.scale) + [floats(e.get("angles", ""), 3)[1]])
            if not cls.startswith("light") or not self.o.lights:
                continue
            col = floats(e.get("_light", "255 255 255 200"))
            if len(col) < 3:
                continue
            power = col[3] if len(col) > 3 else 200.0
            angles = floats(e.get("angles", ""), 3)
            pitch = (floats(e.get("pitch", "0")) or [0])[0] or angles[0]
            p, y = math.radians(pitch), math.radians(angles[1])
            aim = AXES @ np.array([math.cos(y) * math.cos(p), math.sin(y) * math.cos(p), math.sin(p)])
            if cls == "light_environment":
                amb = floats(e.get("_ambient", "")) or [128, 128, 128]
                sun = {"dir": _r(-aim), "color": _r([c / 255 for c in col[:3]], 3), "ambient": _r(
                    [min(1, max(0, c / 255)) for c in (amb + [128, 128])[:3]], 3), "power": power,
                       "fill": amb[3] if len(amb) > 3 else 200.0}
            elif cls in ("light", "light_spot", "light_dynamic") and not self._in_sky(pos) and power > 0:
                row = {"pos": _r(AXES @ pos * self.o.scale), "color": _r([min(1, max(0, c / 255)) for c in col[:3]], 3),
                       "range": round(min(60, max(8, math.sqrt(power) * 2.6 * self.o.scale / 0.075)), 1),
                       "power": round(min(4, max(0.3, power / 200)), 2)}
                if cls == "light_spot":
                    row["dir"] = _r(aim)
                    row["angle"] = min(180, 2 * (floats(e.get("_cone", "45")) or [45])[0])
                lamps.append(row)
        return lamps, sun, spawns

    def sky(self):
        """Six textures for a Roblox Sky, plus fog."""
        ents = self.scene.entities
        name = ents[0].get("skyname", "")
        paint = next((e for e in ents if e.get("classname") == "env_skypaint"), None)
        faces, stars = {}, None
        if paint and paint.get("drawstars", "0") != "0" and paint.get("startexture"):
            shader = self.lib.get(paint["startexture"])
            stars = self.lib._load(shader.base or paint["startexture"], 1024)
        for side in ("rt", "lf", "bk", "ft", "up", "dn"):
            # "painted" is only a placeholder; its real colors are in env_skypaint.
            img = self.lib.sky_face(name + side, self.o.texture_size) if name and not paint else None
            if img is None and paint:
                img = _painted_sky(paint, side, stars)
            if img is None:
                break
            # Roblox names the sides differently and holds the top and bottom the other way round.
            target = {"rt": "Lf", "lf": "Rt", "bk": "Ft", "ft": "Bk", "up": "Up", "dn": "Dn"}[side]
            if side in ("up", "dn"):
                img = img[::-1, ::-1].copy()
            faces[target] = self._texture("skybox/%s%s" % (name, side), img)
        fog = next((e for e in ents if e.get("classname") == "env_fog_controller" and
                    e.get("fogenable", "0") != "0"), None)
        row = None
        if fog:
            start, end = ((floats(fog.get(k, "")) or [d])[0] for k, d in (("fogstart", 500.0), ("fogend", 2000.0)))
            thick = min(1.0, max(0.05, (floats(fog.get("fogmaxdensity", "1")) or [1.0])[0]))
            row = {"color": _r([c / 255 for c in floats(fog.get("fogcolor", ""), 3, 255.0)], 3),
                   "start": round(start * self.o.scale, 1),
                   "end": round((start + (end - start) / thick) * self.o.scale, 1)}
        self.grading = self._grading()
        if name and len(faces) < 6:
            self.log("Sky pictures for '%s' were not found." % name)
        return faces if len(faces) == 6 else None, row

    def _grading(self):
        """Fit the map's color lookup table to a ColorCorrectionEffect."""
        ent = next((e for e in self.scene.entities if e.get("classname") == "color_correction" and
                    e.get("startdisabled", "0") == "0" and
                    (floats(e.get("maxfalloff", "-1")) or [-1])[0] <= 0), None)
        raw = self.fs.read(ent.get("filename", "")) if ent else None
        if not raw or len(raw) != 32 ** 3 * 3:
            return None
        weight = (floats(ent.get("maxweight", "1")) or [1.0])[0]
        lut = np.frombuffer(raw, np.uint8).reshape(-1, 3) / 255.0
        axis = np.linspace(0, 1, 32)
        b, g, r = np.meshgrid(axis, axis, axis, indexing="ij")
        src = np.stack([r, g, b], axis=-1).reshape(-1, 3)
        dst = src + (lut - src) * weight
        gray = src.mean(axis=1, keepdims=True)
        chroma = src - gray
        change = dst - dst.mean(axis=1, keepdims=True)
        spread = float((change * chroma).sum() / (chroma ** 2).sum())
        line = np.abs(chroma).max(axis=1) < 0.02
        slope, base = np.polyfit(gray[line, 0], dst[line].mean(axis=1), 1)
        tint = dst[line].mean(axis=0)
        contrast = float(np.clip(slope - 1, -0.6, 0.6))
        return {"contrast": round(contrast, 3), "brightness": round(float(np.clip(base + (slope - 1) / 2, -0.3, 0.3)), 3),
                "saturation": round(float(np.clip(spread / max(slope, 0.2) - 1, -1, 1)), 3),
                "tint": _r(tint / tint.max(), 3)}

    def decals(self):
        """infodecal entities become small quads on the nearest surface."""
        faces = [f for f in self.scene.faces if f.kind == "brush" and f.entity == 0]
        if not faces:
            return
        lo = np.array([f.verts.min(axis=0) for f in faces]) - 2
        hi = np.array([f.verts.max(axis=0) for f in faces]) + 2
        n = np.array([f.normals[0] for f in faces])
        d = np.array([f.verts[0] @ f.normals[0] for f in faces])
        for e in self.scene.entities:
            if e.get("classname") != "infodecal" or not e.get("texture"):
                continue
            p = np.array(floats(e.get("origin", ""), 3))
            gap = np.abs(n @ p - d)
            gap[~((p >= lo) & (p <= hi)).all(axis=1)] = 1e9
            k = int(gap.argmin())
            mat = self.lib.get(e["texture"])
            img = self.lib.picture(mat, max_size=4096) if gap[k] < 16 else None
            if img is None:
                continue
            up = np.array([0, 0, 1.0]) if abs(n[k][2]) < 0.7 else np.array([0, 1.0, 0])
            right = np.cross(up, n[k])
            right /= np.linalg.norm(right)
            up = np.cross(n[k], right)
            w, h = img.shape[1] * mat.decal_scale / 2, img.shape[0] * mat.decal_scale / 2
            c = p - n[k] * (n[k] @ p - d[k]) + n[k] * 0.6
            verts = np.array([c - right * w - up * h, c + right * w - up * h, c + right * w + up * h,
                              c - right * w + up * h])
            uvs = np.array([(0, 1), (1, 1), (1, 0), (0, 0)], float)
            self.scene.faces.append(Face(mat.name, verts, uvs, np.repeat(n[k][None], 4, 0), fan(4), kind="overlay"))

    # -------------------------------------------------------------------------

    def run(self, map_path, content, out_path):
        low = map_path.lower()
        name = os.path.splitext(os.path.basename(map_path))[0]
        for c in content:
            self.fs.mount_content(c)
        self.progress(0.05)
        if low.endswith(".gma"):
            addon = vfs.Gma(map_path)
            maps = [f for f in addon.files if f.startswith("maps/") and f.endswith(".bsp")]
            if not maps:
                raise ValueError("This addon has no map in it.")
            maps.sort(key=lambda f: -addon.files[f][1])
            name = os.path.basename(maps[0])[:-4]
            self.fs.mount(addon, front=True)
            self.log("Addon map: " + name)
            self.scene = bsp.load(addon.read(maps[0]), self.log)
        elif low.endswith(".bsp"):
            with open(map_path, "rb") as f:
                self.scene = bsp.load(f.read(), self.log)
        elif low.endswith(".vmf"):
            with open(map_path, encoding="utf-8", errors="replace") as f:
                self.scene = vmf.load(f.read(), self.lib, self._picture_size, self.log)
        else:
            raise ValueError("Choose a .bsp, .vmf or .gma file.")
        if self.scene.pak:
            self.fs.mount(self.scene.pak, front=True)
        self.progress(0.2)
        self._merge_static()
        self.log("Building surfaces from %d faces" % len(self.scene.faces))
        self.decals()
        built = self.build_parts()
        world = self.world()
        self.progress(0.35)
        self.log("Building %d props" % len(self.scene.props))
        props = self.props()
        self.progress(0.75)
        self.log("Building collision")
        table, water = self.shapes()
        lamps, sun, spawns = self.lights()
        sky, fog = self.sky()
        self.progress(0.9)
        used = sorted({r["ent"] for r in world} | {r[1] for r in built} | {int(e) for e in np.unique(table[:, 2])})
        entities = {str(i): {"name": self.scene.entities[i].get("targetname") or
                             self.scene.entities[i].get("classname", "entity"),
                             "class": self.scene.entities[i].get("classname", ""),
                             "pivot": _r(AXES @ np.array(floats(self.scene.entities[i].get("origin", ""), 3)) *
                                         self.o.scale)} for i in used if i}
        meta = {"format": 1, "tool": __version__, "map": name, "scale": self.o.scale, "textures": self.textures,
                "materials": self.mats, "meshes": self.meshes, "world": world, "parts": built, "models": self.model_rows,
                "props": props, "entities": entities, "shapes": self.bundle.add(table.tobytes()) if len(table) else -1,
                "shape_count": len(table), "water": water, "lights": lamps, "sun": sun, "sky": sky, "fog": fog, "grading": self.grading, "spawns": spawns}
        files = self.bundle.write(out_path, meta)
        self.progress(1.0)
        lost = sum(1 for p in self.scene.props if vfs.norm(p.model) in self.missing_models)
        self.log("")
        self.log("%s: %d parts, %d meshes, %d textures, %d props, %d invisible collision parts, %d water volumes, %d lights" % (
            name, len(built), len(self.meshes), len(self.textures), len(props), len(table), len(water), len(lamps)))
        self.log("Uploads needed: about %d" % (len(self.textures) + len(self.meshes)))
        for w in self.scene.warnings:
            self.log("Note: " + w)
        if self.missing_textures:
            self.log("%d materials had no picture and use a flat color. Add the game or addon that has them:" %
                     len(self.missing_textures))
            for n in sorted(self.missing_textures)[:200]:
                self.log("   " + n)
        if self.missing_models:
            self.log("%d models could not be read, so %d props are missing:" % (len(self.missing_models), lost))
            for n, why in sorted(self.missing_models.items())[:200]:
                self.log("   %s (%s)" % (n, why))
        for f in files:
            self.log("Wrote %s (%.1f MB)" % (f, os.path.getsize(f) / 1e6))
        return files, meta
