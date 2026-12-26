"""Hammer source map reader (.vmf)."""
import re

import numpy as np

from . import keyvalues as kv
from . import scene as sc


def _solid(block, scene, sizes, entity, draw, solid, water_entity):
    sides = [v for k, v in block if k.lower() == "side" and not isinstance(v, str)]
    planes, info = [], []
    for s in sides:
        f = kv.floats(kv.first(s, "plane", ""))
        if len(f) < 9:
            continue
        a, b, c = np.array(f[:3]), np.array(f[3:6]), np.array(f[6:9])
        n = np.cross(a - b, c - b)
        length = np.linalg.norm(n)
        if length < 1e-6:
            continue
        n = n / length
        planes.append((n, float(n @ a)))
        info.append(s)
    polys = sc.brush_polygons(planes)
    if sum(p is not None for p in polys) < 4:
        return
    names = [kv.first(s, "material", "").replace("\\", "/").lower() for s in info]
    has_disp = any(not isinstance(kv.first(s, "dispinfo", ""), str) for s in info)
    water = water_entity
    for (n, _), poly, s, name in zip(planes, polys, info, names):
        if poly is None:
            continue
        mat, w, h = sizes(name)
        water = water or mat.water
        disp = kv.first(s, "dispinfo", "")
        if has_disp and isinstance(disp, str):
            continue
        if not draw or mat.hidden:
            continue
        u, v = kv.floats(kv.first(s, "uaxis", ""), 5), kv.floats(kv.first(s, "vaxis", ""), 5)
        us, vs = u[4] or 0.25, v[4] or 0.25
        uvs = np.stack([(poly @ np.array(u[:3]) / us + u[3]) / w, (poly @ np.array(v[:3]) / vs + v[3]) / h], axis=1)
        if not isinstance(disp, str):
            if len(poly) != 4:
                continue
            power = int(kv.floats(kv.first(disp, "power", "3"))[0])
            side = (1 << power) + 1
            start = np.array(kv.floats(kv.first(disp, "startposition", ""), 3))

            def rows(key, width):
                got = kv.first(disp, key, [])
                out = np.zeros((side, side, width))
                for k, text in got if not isinstance(got, str) else []:
                    i = int(k[3:])
                    if i < side:
                        out[i] = np.array(kv.floats(text, side * width)).reshape(side, width)
                return out.reshape(-1, width)

            elev = float((kv.floats(kv.first(disp, "elevation", "0")) or [0])[0])
            vecs = rows("normals", 3) * rows("distances", 1) + rows("offsets", 3) + n * elev
            faces, grid = sc.displacement(poly[::-1], start, power, vecs, np.ones(side * side),
                                          rows("alphas", 1)[:, 0], uvs[::-1], name, mat.base2 is not None)
            scene.faces += faces
            scene.disps.append(grid)
            continue
        face = sc.Face(name, poly, uvs, np.repeat(n[None], len(poly), 0), sc.fan(len(poly)), entity)
        face.mapping = (np.array(u[:3]) / us / w, u[3] / w, np.array(v[:3]) / vs / h, v[3] / h)
        scene.faces.append(face)
    if has_disp:
        return
    tools = [t.rsplit("/", 1)[-1] for t in names]
    ghost = ("toolstrigger", "toolshint", "toolsskip", "toolsareaportal", "toolsoccluder", "toolsorigin",
             "toolsfog", "toolsblocklight", "toolsblock_los", "toolsnpcclip", "toolsblockbullets",
             "toolsinvisibleladder", "toolscontrolclip")
    if any(t.startswith(ghost) for t in tools):
        return
    role = "water" if water else "clip" if all(t in ("toolsclip", "toolsplayerclip", "toolsskybox", "toolsskybox2d",
                                                     "toolsinvisible", "toolsgrenadeclip") for t in tools) else "solid"
    if role != "water" and not solid:
        return
    scene.brushes.append(sc.Brush([(n, p) for (n, _), p in zip(planes, polys) if p is not None], role, entity))


def load(text, library, picture_size, log=print):
    tree = kv.parse(text)
    scene = sc.Scene()
    cache = {}

    def sizes(name):
        if name not in cache:
            mat = library.get(name)
            w, h = picture_size(mat)
            cache[name] = (mat, w, h)
        return cache[name]

    def visit(block, index, draw, solid, water):
        for k, v in block:
            if isinstance(v, str):
                continue
            if k.lower() == "solid":
                _solid(v, scene, sizes, index, draw, solid, water)
            elif k.lower() == "hidden":
                continue

    world = kv.first(tree, "world")
    if world is None or isinstance(world, str):
        raise ValueError("This .vmf file has no world section.")
    scene.entities.append(kv.flat(world))
    visit(world, 0, True, True, False)
    for block in kv.every(tree, "entity"):
        if isinstance(block, str):
            continue
        ent = kv.flat(block)
        scene.entities.append(ent)
        cls = ent.get("classname", "").lower()
        if cls == "func_detail" or cls == "func_lod" or cls.startswith("func_viscluster"):
            visit(block, 0, cls != "func_viscluster", cls != "func_viscluster", False)
        else:
            draw, solid = sc.entity_rules(ent)
            visit(block, len(scene.entities) - 1, draw, solid, "water" in cls)
    sc.props_from_entities(scene, include_static=True)
    if any(e.get("classname") == "sky_camera" for e in scene.entities):
        scene.warnings.append("The 3D skybox can only be separated in compiled .bsp maps, so it was left in place.")
    if any(e.get("classname") in ("info_overlay", "infodecal") for e in scene.entities):
        scene.warnings.append("Overlays and decals are only read from compiled .bsp maps.")
    log("VMF: %d faces, %d brushes" % (len(scene.faces), len(scene.brushes)))
    return scene
