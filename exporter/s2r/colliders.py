"""Turns convex brushes and displacements into plain Parts and WedgeParts.

Parts need no upload and match the brush exactly, which mesh collision does not.
Input is in studs and Roblox axes. A shape is (kind, center, 3x3 columns, size).
"""
import numpy as np

from . import parts

BOX, WEDGE = 0, 1
MAX_SIZE = 2048.0
MIN_SIZE = 0.05


def _unit(v):
    n = np.linalg.norm(v)
    return v / n if n > 1e-9 else v


def _emit(out, kind, center, axes, size):
    size = np.maximum(size, MIN_SIZE)
    if (size <= MAX_SIZE).all():
        out.append((kind, center, axes, size))
        return
    if kind == WEDGE:
        out.append((kind, center, axes, np.minimum(size, MAX_SIZE)))
        return
    k = int(np.argmax(size))
    parts = int(np.ceil(size[k] / MAX_SIZE))
    step = size[k] / parts
    small = size.copy()
    small[k] = step
    for i in range(parts):
        _emit(out, kind, center + axes[:, k] * (step * (i + 0.5) - size[k] / 2), axes, small)


def triangle(out, a, b, c, normal, depth):
    """Fill a triangle with up to two wedges reaching `depth` behind it."""
    pts = [a, b, c]
    lengths = [np.linalg.norm(pts[(i + 1) % 3] - pts[i]) for i in range(3)]
    k = int(np.argmax(lengths))
    a, b, c = pts[k], pts[(k + 1) % 3], pts[(k + 2) % 3]
    base = lengths[k]
    if abs(_unit(a - c) @ _unit(b - c)) < 0.002:  # right angle at c: a single wedge fits
        y, z = _unit(b - c), _unit(c - a)
        axes = np.stack([np.cross(y, z), y, z], axis=1)
        _emit(out, WEDGE, (a + b) / 2 - normal * depth / 2, axes,
              np.array([depth, np.linalg.norm(b - c), np.linalg.norm(c - a)]))
        return
    if base < 1e-4:
        return
    z = (b - a) / base
    along = float((c - a) @ z)
    foot = a + z * along
    height = np.linalg.norm(c - foot)
    if height < 0.02:
        return
    y = (c - foot) / height
    for end, length, axis in ((a, along, z), (b, base - along, -z)):
        if length < 0.02:
            continue
        # A WedgePart is full height at +Z and its thickness runs along X.
        axes = np.stack([np.cross(y, axis), y, axis], axis=1)
        _emit(out, WEDGE, (end + c) / 2 - normal * depth / 2, axes, np.array([depth, height, length]))


def _rectangle(poly):
    if len(poly) != 4:
        return None
    u, v = poly[1] - poly[0], poly[3] - poly[0]
    lu, lv = np.linalg.norm(u), np.linalg.norm(v)
    if lu < 1e-4 or lv < 1e-4 or abs(u @ v) > 0.002 * lu * lv:
        return None
    if np.linalg.norm(poly[2] - (poly[0] + u + v)) > 0.002 * (lu + lv) + 0.005:
        return None
    return u / lu, v / lv, lu, lv


def polygon(out, poly, normal, depth):
    rect = _rectangle(poly)
    if rect:
        u, v, lu, lv = rect
        axes = np.stack([u, v, np.cross(u, v)], axis=1)
        _emit(out, BOX, poly.mean(axis=0) - normal * depth / 2, axes, np.array([lu, lv, depth]))
        return
    for i in range(1, len(poly) - 1):
        triangle(out, poly[0], poly[i], poly[i + 1], normal, depth)


def _simplify(poly):
    keep = []
    n = len(poly)
    for i in range(n):
        a, b = _unit(poly[i] - poly[i - 1]), _unit(poly[(i + 1) % n] - poly[i])
        if a @ b < 0.99999:
            keep.append(poly[i])
    return np.array(keep) if len(keep) >= 3 else poly


def _snug_box(polys, tolerance):
    """A single box when it differs from the brush by no more than the tolerance."""
    pts = np.concatenate([p for _, p in polys])
    planes = np.array([n for n, _ in polys])
    dist = np.array([p[0] @ n for n, p in polys])
    best = None
    for n, p in polys:
        for i in range(len(p)):
            u = _unit(p[(i + 1) % len(p)] - p[i])
            axes = np.stack([u, n, np.cross(u, n)], axis=1)
            q = pts @ axes
            lo, hi = q.min(axis=0), q.max(axis=0)
            corners = np.array([[(lo, hi)[(k >> a) & 1][a] for a in range(3)] for k in range(8)]) @ axes.T
            extra = float((corners @ planes.T - dist).max())
            if best is None or extra < best[0]:
                best = (extra, axes @ ((lo + hi) / 2), axes, hi - lo)
    return best[1:] if best and best[0] <= tolerance else None


def _round_off(poly, tolerance):
    """Drop corners of a curve that barely stick out."""
    pts = list(poly)
    while len(pts) > 4:
        heights = []
        for i in range(len(pts)):
            a, b, c = pts[i - 1], pts[i], pts[(i + 1) % len(pts)]
            d = _unit(c - a)
            heights.append(np.linalg.norm((b - a) - d * ((b - a) @ d)))
        k = int(np.argmin(heights))
        if heights[k] > tolerance:
            break
        pts.pop(k)
    return np.array(pts)


def brush(polys, shell=1.0, tolerance=0.0):
    """Shapes for one convex brush given as (outward normal, polygon) pairs."""
    polys = [(n, _simplify(p)) for n, p in polys]
    out = []
    box = _snug_box(polys, max(tolerance, 0.004))
    if box:
        _emit(out, BOX, *box)
        return out
    best = None
    for i, (n, p) in enumerate(polys):
        for j in range(i + 1, len(polys)):
            m, q = polys[j]
            if n @ m > -0.99999 or len(p) != len(q):
                continue
            # A right prism: the two caps line up along the cap normal.
            depth = float((p[0] - q[0]) @ n)
            moved = p - n * depth
            gap = np.linalg.norm(moved[:, None] - q[None], axis=2).min(axis=1).max()
            if gap > 0.01:
                continue
            score = (0 if _rectangle(p) else 1, len(p))
            if best is None or score < best[0]:
                best = (score, n, p, depth)
    if best:
        _, n, p, depth = best
        polygon(out, _round_off(p, tolerance / 2) if tolerance else p, n, depth)
        return out
    everything = np.concatenate([p for _, p in polys])
    for n, p in polys:
        room = float((p[0] @ n) - (everything @ n).min())
        polygon(out, p, n, max(MIN_SIZE, min(shell, room)))
    return out


def grid(points, up, tolerance, thickness=1.0):
    """Shapes for a displacement: flat areas become one slab, rough ones are split."""
    out = []
    across = np.cross(points[-1, -1] - points[0, 0], points[-1, 0] - points[0, -1])
    sign = 1.0 if across @ up >= 0 else -1.0

    def slab(a, b, c, d, sub):
        """One box for the whole patch when it is nearly flat and nearly square-cornered."""
        n = _unit(np.cross(c - a, d - b)) * sign
        u = _unit((b - a) + (c - d))
        u = _unit(u - n * (u @ n))
        axes = np.stack([u, n, np.cross(u, n)], axis=1)
        q = sub.reshape(-1, 3) @ axes
        lo, hi = q.min(axis=0), q.max(axis=0)
        if hi[1] - lo[1] > tolerance * 1.5:
            return False
        corners = np.array([a, b, c, d]) @ axes
        slack = max(tolerance, 0.12 * min(hi[0] - lo[0], hi[2] - lo[2]))
        for x in (lo[0], hi[0]):
            for z in (lo[2], hi[2]):
                if np.hypot(corners[:, 0] - x, corners[:, 2] - z).min() > slack:
                    return False
        top = (lo[1] + hi[1]) / 2
        center = axes @ np.array([(lo[0] + hi[0]) / 2, top - thickness / 2, (lo[2] + hi[2]) / 2])
        _emit(out, BOX, center, axes, np.array([hi[0] - lo[0], thickness, hi[2] - lo[2]]))
        return True

    def patch(i, j, size):
        a, b = points[i, j], points[i, j + size]
        c, d = points[i + size, j + size], points[i + size, j]
        if tolerance > 0.01 and slab(a, b, c, d, points[i:i + size + 1, j:j + size + 1]):
            return
        if size > 1:
            sub = points[i:i + size + 1, j:j + size + 1]
            t = np.linspace(0, 1, size + 1)
            s, r = t[:, None, None], t[None, :, None]
            flat = (a * (1 - r) + b * r) * (1 - s) + (d * (1 - r) + c * r) * s
            if np.linalg.norm(sub - flat, axis=2).max() > tolerance:
                h = size // 2
                for x, y in ((i, j), (i + h, j), (i, j + h), (i + h, j + h)):
                    patch(x, y, h)
                return
        n = _unit(np.cross(c - a, d - b)) * sign
        quad = np.array([a, b, c, d])
        if abs((b - a) @ n) + abs((c - b) @ n) < tolerance * 0.2 and _rectangle(quad):
            polygon(out, quad, n, thickness)
            return
        for tri in ((a, b, c), (a, c, d)):
            m = _unit(np.cross(tri[1] - tri[0], tri[2] - tri[0])) * sign
            triangle(out, *tri, m, thickness)

    patch(0, 0, points.shape[0] - 1)
    return out


def block(polys):
    """One box that covers the brush (used for water)."""
    pts = np.concatenate([p for _, p in polys])
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    return (BOX, (lo + hi) / 2, np.eye(3), np.maximum(hi - lo, MIN_SIZE))


def contains(shape, p, slack=1e-3):
    """Is a point inside a shape? Used by the tests."""
    kind, center, axes, size = shape
    q = axes.T @ (p - center)
    if (np.abs(q) > size / 2 + slack).any():
        return False
    return kind == BOX or q[1] / size[1] <= q[2] / size[2] + slack / min(size[1], size[2])
