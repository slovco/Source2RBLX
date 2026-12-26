"""Source model reader: .mdl + .vvd + .vtx for the mesh, .phy for collision."""
import struct

import numpy as np

from .vfs import norm


def _cstr(data, pos):
    return data[pos:data.index(b"\0", pos)].decode("utf-8", "replace")


class ModelMesh:
    def __init__(self, material, pos, normal, uv, tris):
        self.material, self.pos, self.normal, self.uv, self.tris = material, pos, normal, uv, tris


class Model:
    def __init__(self):
        self.meshes = []       # material index per mesh
        self.textures = []     # candidate material paths per texture index
        self.skins = [[]]      # skin family -> texture index list
        self.convexes = 0      # 0 means that Source gives it no collision


def _strip_groups(vtx, mesh_pos, header):
    count, off = struct.unpack_from("<ii", vtx, mesh_pos)
    tris = []
    for g in range(count):
        base = mesh_pos + off + g * header
        nv, vo, ni, io, ns, so = struct.unpack_from("<6i", vtx, base)
        if min(nv, vo, ni, io) < 0 or base + vo + nv * 9 > len(vtx) or base + io + ni * 2 > len(vtx) or ni % 3:
            raise ValueError("strip group layout")
        if ni == 0:
            continue
        idx = np.frombuffer(vtx, np.uint16, ni, base + io).astype(np.int64)
        raw = np.frombuffer(vtx, np.uint8, nv * 9, base + vo).reshape(nv, 9)
        ids = raw[:, 4].astype(np.int64) | (raw[:, 5].astype(np.int64) << 8)
        if idx.max() >= nv:
            raise ValueError("strip group indices")
        tris.append(ids[idx].reshape(-1, 3))
    return np.concatenate(tris) if tris else np.zeros((0, 3), np.int64)


def _count_convexes(phy):
    """Number of convex pieces in the collision model."""
    size, _, solids = struct.unpack_from("<iii", phy, 0)
    pos, total = size, 0
    for _ in range(solids):
        length = struct.unpack_from("<i", phy, pos)[0]
        body = pos + 4
        surf = body + 28 if phy[body:body + 4] == b"VPHY" else body
        root = surf + struct.unpack_from("<i", phy, surf + 32)[0]
        todo = [root]
        while todo and total < 512:
            node = todo.pop()
            right, ledge = struct.unpack_from("<ii", phy, node)
            if right == 0:
                total += 1
            else:
                todo += [node + 28, node + right]
        pos = body + length
    return max(1, total)


def load(fs, path):
    path = norm(path)
    mdl = fs.read(path)
    if mdl is None:
        return None
    if mdl[:4] != b"IDST":
        raise ValueError("not a Source model")
    stem = path[:-4]
    vvd = fs.read(stem + ".vvd")
    vtx = None
    for ext in (".dx90.vtx", ".dx80.vtx", ".sw.vtx", ".vtx"):
        vtx = fs.read(stem + ext)
        if vtx:
            break
    if not vvd or not vtx:
        raise ValueError("missing .vvd or .vtx")

    model = Model()
    i32 = lambda o: struct.unpack_from("<i", mdl, o)[0]
    ntex, texo, ncd, cdo, nref, nfam, skino, nbody, bodyo = struct.unpack_from("<9i", mdl, 204)
    folders = [_cstr(mdl, i32(cdo + 4 * i)) for i in range(ncd)]
    for i in range(ntex):
        base = texo + 64 * i
        name = _cstr(mdl, base + i32(base))
        model.textures.append([norm(f + "/" + name) for f in folders] + [norm(name)])
    if nfam and nref:
        refs = struct.unpack_from("<%dh" % (nfam * nref), mdl, skino)
        model.skins = [list(refs[f * nref:(f + 1) * nref]) for f in range(nfam)]
    else:
        model.skins = [list(range(ntex))]

    nfix, fixo, vdata = struct.unpack_from("<iii", vvd, 48)
    nverts = struct.unpack_from("<i", vvd, 16)[0]
    dtype = np.dtype([("w", "<f4", 3), ("b", "u1", 4), ("p", "<f4", 3), ("n", "<f4", 3), ("t", "<f4", 2)])
    if nfix:
        parts = []
        for i in range(nfix):
            _, src, cnt = struct.unpack_from("<iii", vvd, fixo + 12 * i)
            parts.append(np.frombuffer(vvd, dtype, cnt, vdata + src * 48))
        verts = np.concatenate(parts)
    else:
        verts = np.frombuffer(vvd, dtype, nverts, vdata)

    vbody = struct.unpack_from("<i", vtx, 32)[0]
    for b in range(nbody):
        bp = bodyo + 16 * b
        _, nmodels, _, modelo = struct.unpack_from("<4i", mdl, bp)
        if nmodels < 1:
            continue
        # The first choice of every body group, which is what a map shows by default.
        mp = bp + modelo
        nmesh, mesho, _, vertbytes = struct.unpack_from("<4i", mdl, mp + 72)
        vb = vbody + 8 * b
        vm = vb + struct.unpack_from("<i", vtx, vb + 4)[0]
        vl = vm + struct.unpack_from("<i", vtx, vm + 4)[0]
        lod_meshes, lod_off = struct.unpack_from("<ii", vtx, vl)
        for m in range(min(nmesh, lod_meshes)):
            sm = mp + mesho + 116 * m
            mat, _, _, voff = struct.unpack_from("<4i", mdl, sm)
            vmesh = vl + lod_off + 9 * m
            tris = None
            for header in (25, 33):  # newer branches add two fields to the header
                try:
                    tris = _strip_groups(vtx, vmesh, header)
                    break
                except (ValueError, struct.error):
                    continue
            if tris is None:
                raise ValueError("unknown .vtx layout")
            if not len(tris):
                continue
            ids = tris + voff + vertbytes // 48
            if ids.max() >= len(verts):
                raise ValueError("vertex index out of range")
            used, inv = np.unique(ids, return_inverse=True)
            v = verts[used]
            model.meshes.append(ModelMesh(mat, v["p"].astype(np.float64), v["n"].astype(np.float64),
                                          v["t"].astype(np.float64), inv.reshape(-1, 3)))
    phy = fs.read(stem + ".phy")
    if phy:
        try:
            model.convexes = _count_convexes(phy)
        except (struct.error, IndexError):
            model.convexes = 1
    return model
