"""What both map readers produce. All values are in Source units and axes."""
import math

import numpy as np

from .keyvalues import floats

CONTENTS_SOLID = 0x1
CONTENTS_WINDOW = 0x2
CONTENTS_GRATE = 0x8
CONTENTS_SLIME = 0x10
CONTENTS_WATER = 0x20
CONTENTS_PLAYERCLIP = 0x10000


class Face:
    __slots__ = ("material", "verts", "uvs", "normals", "tris", "entity", "kind", "alphas", "mapping")

    def __init__(self, material, verts, uvs, normals, tris, entity=0, kind="brush"):
        self.material = material  # name
        self.verts = verts        # (n, 3)
        self.uvs = uvs            # (n, 2), in texture repeats
        self.normals = normals    # (n, 3)
        self.tris = tris          # (m, 3), counter-clockwise seen from the front
        self.entity = entity      # 0 is the world, otherwise an index into Scene.entities
        self.kind = kind          # brush, disp or overlay
        self.mapping = None       # flat faces: u = gu . p + cu, v = gv . p + cv
        self.alphas = None        # blend between two textures, one value per vertex of a displacement


class Brush:
    __slots__ = ("polys", "role", "entity")

    def __init__(self, polys, role, entity=0):
        self.polys = polys  # list of (normal, (n, 3) verts, counter-clockwise from outside)
        self.role = role    # solid, clip, water
        self.entity = entity


class Prop:
    __slots__ = ("model", "origin", "angles", "skin", "solid", "scale", "name", "kind")

    def __init__(self, model, origin, angles, skin=0, solid=6, scale=1.0, name="", kind="static"):
        self.model, self.origin, self.angles = model, np.array(origin, float), angles
        self.skin, self.solid, self.scale, self.name, self.kind = skin, solid, scale, name, kind


class DispGrid:
    """A displacement as a square height grid, kept for collision."""
    __slots__ = ("points", "up")

    def __init__(self, points, up):
        self.points = points  # (side, side, 3)
        self.up = up          # roughly where the visible side points


class Scene:
    def __init__(self):
        self.faces = []
        self.brushes = []
        self.props = []
        self.disps = []
        self.entities = []       # list of dict; index 0 is worldspawn
        self.fallback = {}       # material name -> average color from the compiler
        self.sky_box = None      # (mins, maxs) of the miniature 3D skybox room
        self.pak = None
        self.warnings = []


def rotation(angles):
    """Matrix for a Source QAngle (pitch, yaw, roll)."""
    p, y, r = (math.radians(a) for a in angles)
    cp, sp, cy, sy, cr, sr = math.cos(p), math.sin(p), math.cos(y), math.sin(y), math.cos(r), math.sin(r)
    return np.array([
        [cp * cy, sr * sp * cy - cr * sy, cr * sp * cy + sr * sy],
        [cp * sy, sr * sp * sy + cr * cy, cr * sp * sy - sr * cy],
        [-sp, sr * cp, cr * cp],
    ])


def clip(poly, normal, dist, keep_front=False):
    """Clip a convex polygon by a plane; keeps the back side unless told otherwise."""
    d = poly @ normal - dist
    if keep_front:
        d = -d
    eps = 1e-3
    if (d <= eps).all():
        return poly
    if (d >= -eps).all():
        return None
    out = []
    n = len(poly)
    for i in range(n):
        a, b, da, db = poly[i], poly[(i + 1) % n], d[i], d[(i + 1) % n]
        if da <= eps:
            out.append(a)
        if (da < -eps and db > eps) or (da > eps and db < -eps):
            out.append(a + (b - a) * (da / (da - db)))
    return np.array(out) if len(out) >= 3 else None


def brush_polygons(planes):
    """Intersect half spaces. Returns one polygon per plane, or None when a plane adds no face."""
    out = []
    for i, (n, d) in enumerate(planes):
        up = np.array([1.0, 0, 0]) if abs(n[2]) > 0.7 else np.array([0, 0, 1.0])
        u = np.cross(up, n)
        u /= np.linalg.norm(u)
        v = np.cross(n, u)
        c, s = n * d, 80000.0
        poly = np.array([c - u * s - v * s, c + u * s - v * s, c + u * s + v * s, c - u * s + v * s])
        for j, (n2, d2) in enumerate(planes):
            if j == i:
                continue
            if n @ n2 > 0.99999 and abs(d - d2) < 0.01:
                if j < i:  # duplicate plane
                    poly = None
                    break
                continue
            poly = clip(poly, n2, d2)
            if poly is None:
                break
        if poly is not None:
            gap = np.linalg.norm(poly - np.roll(poly, 1, axis=0), axis=1) > 0.02
            poly = poly[gap]
            if len(poly) < 3 or np.abs(poly).max() > 70000:
                poly = None
        out.append(poly)
    return out


def fan(n):
    return np.array([(0, i, i + 1) for i in range(1, n - 1)], np.int64)


def displacement(corners, start, power, vecs, dists, alphas, corner_uvs, material, blend):
    """Build a displacement. Returns (faces, grid)."""
    side = (1 << power) + 1
    first = int(np.argmin(((corners - start) ** 2).sum(axis=1)))
    c = np.roll(corners, -first, axis=0)
    t = np.roll(corner_uvs, -first, axis=0)
    s = np.linspace(0, 1, side)[:, None, None]
    r = np.linspace(0, 1, side)[None, :, None]

    def mix(q):
        left = q[0] + (q[1] - q[0]) * s
        right = q[3] + (q[2] - q[3]) * s
        return left + (right - left) * r

    pts = mix(c) + (vecs * dists[:, None]).reshape(side, side, 3)
    uvs = mix(t).reshape(-1, 2)
    flat = pts.reshape(-1, 3)
    tris = []
    for i in range(side - 1):
        for j in range(side - 1):
            a, b, d, e = i * side + j, i * side + j + 1, (i + 1) * side + j, (i + 1) * side + j + 1
            tris += [(a, b, e), (a, e, d)] if (i + j) % 2 == 0 else [(a, b, d), (b, e, d)]
    tris = np.array(tris, np.int64)
    base_n = np.cross(c[1] - c[0], c[3] - c[0])
    # Source winds faces clockwise, so the visible side is opposite to base_n.
    fn = np.cross(flat[tris[:, 1]] - flat[tris[:, 0]], flat[tris[:, 2]] - flat[tris[:, 0]])
    if (fn.sum(axis=0) @ -base_n) < 0:
        tris = tris[:, ::-1]
        fn = -fn
    normals = np.zeros_like(flat)
    for k in range(3):
        np.add.at(normals, tris[:, k], fn)
    length = np.linalg.norm(normals, axis=1, keepdims=True)
    normals = np.where(length > 1e-9, normals / np.maximum(length, 1e-9), -base_n / max(1e-9, np.linalg.norm(base_n)))
    face = Face(material, flat, uvs, normals, tris, kind="disp")
    if blend:
        if alphas.min() > 235:
            face.material += "|2"
        elif alphas.max() > 20:
            face.alphas = np.array(alphas, float)
    return [face], DispGrid(pts, -base_n / max(1e-9, np.linalg.norm(base_n)))


def split_blend(face):
    """Cheap version of a blended displacement: every triangle shows one of the two textures."""
    second = face.alphas[face.tris].mean(axis=1) > 127
    out = []
    for flag, name in ((False, face.material), (True, face.material + "|2")):
        part = face.tris[second == flag]
        if len(part):
            used, inv = np.unique(part, return_inverse=True)
            out.append(Face(name, face.verts[used], face.uvs[used], face.normals[used], inv.reshape(-1, 3), kind="disp"))
    return out


SKIP_BRUSH_ENTITIES = ("trigger_", "func_areaportal", "func_occluder", "func_dustmotes", "func_dustcloud",
                       "func_smokevolume", "func_precipitation", "func_vehicleclip", "func_no", "func_viscluster",
                       "func_buyzone", "func_bomb_target", "func_hostage", "func_respawnroom", "func_capturezone",
                       "func_regenerate", "func_nav", "func_ladder", "func_changeclass", "func_flagdetectionzone",
                       "func_useableladder", "func_fog", "env_", "momentary_", "game_", "point_")


def entity_rules(ent):
    """(draw it?, collide with it?) for a brush entity."""
    cls = ent.get("classname", "").lower()
    if cls.startswith("func_respawnroomvisualizer"):
        return True, False
    if cls.startswith(SKIP_BRUSH_ENTITIES):
        return False, False
    draw = ent.get("rendermode", "0") != "10" and not (
        cls == "func_brush" and ent.get("startdisabled", "0") not in ("0", ""))
    solid = cls not in ("func_illusionary", "func_water", "func_water_analog", "func_conveyor_visual") and draw
    if cls == "func_brush" and ent.get("solidity", "0") == "1":
        solid = False
    return draw, solid


def props_from_entities(scene, include_static):
    for ent in scene.entities:
        cls = ent.get("classname", "").lower()
        model = ent.get("model", "")
        if not cls.startswith("prop_") or not model.lower().endswith(".mdl"):
            continue
        static = cls in ("prop_static", "prop_detail", "prop_detail_sprite")
        if static and not include_static:
            continue
        angles = floats(ent.get("angles", ""), 3)
        scale = (floats(ent.get("modelscale", ent.get("uniformscale", "1"))) or [1.0])[0] or 1.0
        scene.props.append(Prop(model, floats(ent.get("origin", ""), 3), angles,
                                int((floats(ent.get("skin", "0")) or [0])[0]),
                                int((floats(ent.get("solid", "6")) or [6])[0]), scale,
                                ent.get("targetname", ""), "static" if static else cls))
