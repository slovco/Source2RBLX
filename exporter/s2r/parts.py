"""Turns brushes into real, textured Parts and WedgeParts.

Everything here is in studs and Roblox axes. A piece is a dict with its kind, center, axes
(columns), size and up to six textured faces. Face mappings stay in world space, which makes
merging neighbours simple.
"""
import numpy as np

BOX, WEDGE = 0, 1
MAX_PIECES = 4   # a brush that needs more than this is a curve and stays a mesh
EPS = 0.004

# Per face: outward normal, direction of S (right), direction of T (down), corner of the picture.
FACES = {
    "Right": ((1, 0, 0), (0, 0, -1), (0, -1, 0), (1, 1, 1)),
    "Left": ((-1, 0, 0), (0, 0, 1), (0, -1, 0), (-1, 1, -1)),
    "Top": ((0, 1, 0), (-1, 0, 0), (0, 0, -1), (1, 1, 1)),
    "Bottom": ((0, -1, 0), (1, 0, 0), (0, 0, -1), (-1, -1, 1)),
    "Back": ((0, 0, 1), (1, 0, 0), (0, -1, 0), (-1, 1, 1)),
    "Front": ((0, 0, -1), (-1, 0, 0), (0, -1, 0), (1, 1, -1)),
}


def _unit(v):
    return v / max(np.linalg.norm(v), 1e-12)


def area(poly):
    return np.linalg.norm(np.cross(poly[1:-1] - poly[0], poly[2:] - poly[0]).sum(axis=0)) / 2


def overlap(p, q, n):
    """Area shared by two convex polygons on one plane, both counter-clockwise around n."""
    if (p.max(axis=0) < q.min(axis=0) - EPS).any() or (q.max(axis=0) < p.min(axis=0) - EPS).any():
        return 0.0
    out = p
    for i in range(len(q)):
        a, b = q[i], q[(i + 1) % len(q)]
        inward = np.cross(n, b - a)
        length = np.linalg.norm(inward)
        if length < 1e-6:
            continue
        d = (out - a) @ (inward / length)
        keep = []
        for k in range(len(out)):
            j = (k + 1) % len(out)
            if d[k] >= 0:
                keep.append(out[k])
            if (d[k] > 0) != (d[j] > 0) and abs(d[k] - d[j]) > 1e-9:
                keep.append(out[k] + (out[j] - out[k]) * (d[k] / (d[k] - d[j])))
        if len(keep) < 3:
            return 0.0
        out = np.array(keep)
    return area(out)


def _box(lo, hi, x, y, n, base):
    axes = np.stack([x, y, np.cross(x, y)], axis=1)
    mid = x * (lo[0] + hi[0]) / 2 + y * (lo[1] + hi[1]) / 2
    return {"kind": BOX, "c": mid + n * (base[0] + base[1]) / 2, "axes": axes,
            "size": np.array([hi[0] - lo[0], hi[1] - lo[1], base[1] - base[0]])}


def _wedge(corner, a, b, x, y, n, base):
    """Right triangle: the right angle sits at `corner`, the legs end at a and b (2D points)."""
    p = [x * q[0] + y * q[1] + n * (base[0] + base[1]) / 2 for q in (corner, a, b)]
    z, up = _unit(p[0] - p[1]), _unit(p[2] - p[0])
    return {"kind": WEDGE, "c": (p[1] + p[2]) / 2, "axes": np.stack([np.cross(up, z), up, z], axis=1),
            "size": np.array([base[1] - base[0], np.linalg.norm(p[2] - p[0]), np.linalg.norm(p[0] - p[1])])}


def _slabs(poly, x, y, n, base):
    """Cut a convex polygon into boxes and right triangles along one direction, or None."""
    q = np.stack([poly @ x, poly @ y], axis=1)
    cuts = [v for i, v in enumerate(sorted(q[:, 0])) if i == 0 or True]
    xs = [cuts[0]]
    for v in cuts[1:]:
        if v - xs[-1] > EPS:
            xs.append(v)

    def bounds(at):
        ys = []
        for i in range(len(q)):
            a, b = q[i], q[(i + 1) % len(q)]
            lo, hi = min(a[0], b[0]), max(a[0], b[0])
            if lo - EPS <= at <= hi + EPS and hi - lo > EPS:
                ys.append(a[1] + (b[1] - a[1]) * np.clip((at - a[0]) / (b[0] - a[0]), 0, 1))
        return (min(ys), max(ys)) if ys else None

    out, last = [], None
    for x0, x1 in zip(xs[:-1], xs[1:]):
        inset = (x1 - x0) * 1e-4
        l, r = bounds(x0 + inset), bounds(x1 - inset)
        if l is None or r is None:
            return None
        low, high = max(l[0], r[0]), min(l[1], r[1])
        if high < low - EPS:
            return None
        if high - low > EPS:
            if last is not None and abs(last[0] - low) < EPS and abs(last[1] - high) < EPS:
                x_start = last[2]
                out.remove(last[3])
            else:
                x_start = x0
            piece = _box((x_start, low), (x1, high), x, y, n, base)
            out.append(piece)
            last = (low, high, x_start, piece)
        else:
            last = None
        for left, right, level in ((l[1], r[1], high), (l[0], r[0], low)):
            if abs(left - right) <= EPS:
                continue
            tall_left = abs(left - level) > abs(right - level)
            cx, ox = (x0, x1) if tall_left else (x1, x0)
            tip = left if tall_left else right
            out.append(_wedge((cx, level), (ox, level), (cx, tip), x, y, n, base))
    return out


def decompose(polys, limit=MAX_PIECES):
    """Pieces that fill a brush exactly, or None when it is not a simple prism."""
    best = None
    for i, (n, p) in enumerate(polys):
        for m, q in polys[i + 1:]:
            if n @ m > -0.99999 or len(p) != len(q):
                continue
            depth = float((p[0] - q[0]) @ n)
            if np.linalg.norm((p - n * depth)[:, None] - q[None], axis=2).min(axis=1).max() > 0.01:
                continue
            top = float(p[0] @ n)
            for k in range(len(p)):
                x = _unit(p[(k + 1) % len(p)] - p[k])
                got = _slabs(p, x, np.cross(n, x), n, (top - depth, top))
                if got and len(got) <= limit and (best is None or len(got) < len(best)):
                    best = got
            if best and len(best) == 1:
                return best
    return best


def face_frame(piece, name):
    """World-space (normal, S, T, corner) of a face. T is per stud of the picture's vertical."""
    n, s, t, corner = (np.array(v, float) for v in FACES[name])
    if piece["kind"] == WEDGE:
        _, sy, sz = piece["size"]
        if name == "Front":
            return None
        if name == "Top":
            n = _unit(np.array([0, sz, -sy]))
            t = np.array([0, -sy / sz, -1.0])
    axes = piece["axes"]
    return axes @ n, axes @ s, axes @ t, piece["c"] + axes @ (corner * piece["size"] / 2)


def picture_layout(frame, mapping, size):
    """Texture settings (tile U, tile V, offset U, offset V, rotation, mirrored) or None."""
    _, s, t, corner = frame
    gu, cu, gv, cv = mapping
    a, b, c, d = gu @ s, gu @ t, gv @ s, gv @ t
    u0, v0 = gu @ corner + cu, gv @ corner + cv
    flip = a * d - b * c < 0
    if flip:
        a, b, u0 = -a, -b, -u0
    slack = 0.02 / max(size, 1.0)
    if abs(b) < slack and abs(c) < slack and a * d > 0:
        rot, tu, tv = (0, 1 / a, 1 / d) if a > 0 else (180, -1 / a, -1 / d)
    elif abs(a) < slack and abs(d) < slack and b * c < 0:
        rot, tu, tv = (90, -1 / c, 1 / b) if b > 0 else (270, 1 / c, -1 / b)
    else:
        return None
    if not (0.01 < tu < 2000 and 0.01 < tv < 2000):
        return None
    return tu, tv, (u0 % 1) * tu, (v0 % 1) * tv, rot, flip


def _axis_box(piece):
    """Bounds of an axis-aligned box piece, or None."""
    if piece["kind"] != BOX or (np.abs(piece["axes"]).max(axis=0) < 0.99999).any():
        return None
    half = np.abs(piece["axes"]) @ (piece["size"] / 2)
    return piece["c"] - half, piece["c"] + half


def merge(pieces):
    """Join wedge pairs that fill a box, then boxes that continue each other."""
    out, pairs = [], {}
    for p in pieces:
        if p["kind"] == WEDGE:
            key = (tuple(np.round(p["c"], 2)), round(float(p["size"][0]), 2), p["group"])
            other = pairs.pop(key, None)
            if other and abs(p["axes"][:, 2] @ other["axes"][:, 2]) > 0.9999 and \
                    np.allclose(p["size"], other["size"], atol=0.01) and p["axes"][:, 2] @ other["axes"][:, 2] < 0 \
                    and p["axes"][:, 1] @ other["axes"][:, 1] < 0:
                sides = [s for s in p["sides"] + other["sides"]
                         if np.abs(p["axes"].T @ s[0]).max() > 0.9999]
                caps = {}
                for s in sides:  # both wedges must agree on every shared cap
                    caps.setdefault(tuple(np.round(s[0], 3)), set()).add(s[1])
                if all(len(v) == 1 for v in caps.values()):
                    unique = {tuple(np.round(s[0], 3)): s for s in sides}
                    out.append({**p, "kind": BOX, "sides": list(unique.values())})
                    continue
                out.append(other)
                out.append(p)
                continue
            if other:
                out.append(other)
            pairs[key] = p
        else:
            out.append(p)
    out += pairs.values()

    boxes, rest = [], []
    for p in out:
        b = _axis_box(p)
        if b is None:
            rest.append(p)
        else:
            sides = {}
            for normal, side, *_ in p["sides"]:
                k = int(np.argmax(np.abs(normal)))
                sides[(k, normal[k] > 0)] = side
            boxes.append([b[0], b[1], sides, p["group"]])
    changed = True
    while changed:
        changed = False
        for k in range(3):
            i, j = [v for v in range(3) if v != k]
            lines = {}
            for box in boxes:
                lo, hi = box[0], box[1]
                key = (round(lo[i], 2), round(hi[i], 2), round(lo[j], 2), round(hi[j], 2), box[3])
                lines.setdefault(key, []).append(box)
            boxes = []
            for row in lines.values():
                row.sort(key=lambda b: b[0][k])
                cur = row[0]
                for nxt in row[1:]:
                    faces = [(v, s) for v in (i, j) for s in (False, True)]
                    same = all(cur[2].get(f) == nxt[2].get(f) or cur[2].get(f) is None and nxt[2].get(f) is None
                               for f in faces)
                    if same and abs(nxt[0][k] - cur[1][k]) < 0.01 and nxt[1][k] - cur[0][k] <= 2048:
                        sides = {f: v for f, v in cur[2].items() if f != (k, True)}
                        if (k, True) in nxt[2]:
                            sides[(k, True)] = nxt[2][(k, True)]
                        hi = cur[1].copy()
                        hi[k] = nxt[1][k]
                        cur = [cur[0], hi, sides, cur[3]]
                        changed = True
                    else:
                        boxes.append(cur)
                        cur = nxt
                boxes.append(cur)
    for lo, hi, sides, group in boxes:
        rows = []
        for (k, positive), side in sides.items():
            normal = np.zeros(3)
            normal[k] = 1 if positive else -1
            rows.append((normal, side))
        rest.append({"kind": BOX, "c": (lo + hi) / 2, "axes": np.eye(3), "size": hi - lo, "sides": rows, "group": group})
    return rest
