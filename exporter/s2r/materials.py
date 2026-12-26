"""VMT lookup: which picture a material shows, and how."""
import struct

import numpy as np
from PIL import Image

from . import keyvalues as kv
from . import vtf

TOOL_KEEP = ("tools/toolsblack",)


def _truthy(value):
    f = kv.floats(value or "")
    return bool(f and f[0] != 0)


def _tint(value):
    """$color: "[1 1 1]" is 0-1, "{255 255 255}" is 0-255."""
    if not value:
        return None
    f = kv.floats(value)
    if len(f) == 1:
        f = f * 3
    if len(f) < 3:
        return None
    if "{" in value:
        f = [x / 255 for x in f]
    # Keep the hue only. Mappers use the overall level to balance Source's exposure, which Roblox lacks.
    top = max(f[:3])
    if top <= 0:
        return None
    f = [max(0.0, x / top) ** (1 / 2.2) for x in f[:3]]
    return None if min(f) > 0.97 else f


class Material:
    def __init__(self, name):
        self.name = name
        self.shader = ""
        self.base = None
        self.base2 = None
        self.mode = "opaque"  # opaque, cutout, blend
        self.opacity = 1.0
        self.double = False
        self.glow = False
        self.water = False
        self.hidden = False
        self.tint = None
        self.bump = None
        self.modulate = None  # picture that shapes the blend between two ground textures
        self.second = None  # multiplied over the picture by the two-texture shaders
        self.ssbump = False
        self.detail = None  # (texture, scale, strength, blend mode)
        self.decal_scale = 0.25
        self.found = False


class MaterialLibrary:
    def __init__(self, fs, log=print):
        self.fs = fs
        self.log = log
        self.cache = {}

    def _params(self, path, depth=0):
        raw = self.fs.read(path)
        if raw is None or depth > 8:
            return None, None
        tree = kv.parse(raw.decode("utf-8", "replace"))
        blocks = [(k, v) for k, v in tree if not isinstance(v, str)]
        if not blocks:
            return None, None
        shader, body = blocks[0]
        if shader.lower() == "patch":
            include = kv.first(body, "include")
            base_shader, params = self._params(include, depth + 1) if isinstance(include, str) else (None, None)
            params = params or {}
            for group in ("insert", "replace"):
                extra = kv.first(body, group)
                if extra and not isinstance(extra, str):
                    params.update(kv.flat(extra))
            return base_shader or "", params
        params = kv.flat(body)
        for k, v in body:  # shader fallbacks such as "LightmappedGeneric_DX9" or ">=dx90"
            if not isinstance(v, str) and ("dx9" in k.lower() or k.lower().startswith(shader.lower())):
                for ck, cv in kv.flat(v).items():
                    params.setdefault(ck, cv)
        return shader, params

    def get(self, name):
        key = name.replace("\\", "/").lower().strip("/")
        if key.endswith(".vmt"):
            key = key[:-4]
        if key in self.cache:
            return self.cache[key]
        mat = self.cache[key] = Material(key)
        shader, p = self._params("materials/" + key + ".vmt")
        if key.startswith("tools/") and not key.startswith(TOOL_KEEP):
            mat.hidden = True
        if p is None:
            return mat
        mat.found = True
        mat.shader = shader.lower()
        mat.base = p.get("$basetexture") or p.get("%tooltexture" if not mat.hidden else "")
        mat.base2 = p.get("$basetexture2")
        mat.modulate = p.get("$blendmodulatetexture")
        mat.water = mat.shader.startswith("water") or _truthy(p.get("%compilewater"))
        if any(_truthy(p.get(k)) for k in ("%compilesky", "%compilehint", "%compileskip", "%compiletrigger",
                                           "%compilenodraw", "%compileorigin", "%compileclip",
                                           "%playerclip", "%compileplayerclip", "%compilenpcclip",
                                           "%compileinvisible", "%compileareaportal", "$no_draw")):
            mat.hidden = True
        if _truthy(p.get("$alphatest")):
            mat.mode = "cutout"
        elif _truthy(p.get("$additive")):  # often set together with $translucent, and it wins
            mat.mode = "additive"
        elif _truthy(p.get("$translucent")):
            mat.mode = "blend"
        elif "decalmodulate" in mat.shader or "modulate" in mat.shader:
            mat.mode = "modulate"
        alpha = kv.floats(p.get("$alpha", ""))
        if alpha:
            mat.opacity = min(1.0, max(0.0, alpha[0]))
        mat.double = _truthy(p.get("$nocull"))
        mat.second = p.get("$texture2") if "twotexture" in mat.shader else None
        mat.bump = p.get("$bumpmap") or p.get("$normalmap")
        mat.ssbump = _truthy(p.get("$ssbump"))
        mat.decal_scale = (kv.floats(p.get("$decalscale", "")) or [0.25])[0]
        if p.get("$detail"):
            num = lambda k, d: (kv.floats(p.get(k, "")) or [d])[0]
            mat.detail = (p["$detail"], num("$detailscale", 4.0), num("$detailblendfactor", 1.0),
                          int(num("$detailblendmode", 0)))
        mat.glow = _truthy(p.get("$selfillum")) or (mat.shader == "unlitgeneric" and mat.mode == "opaque")
        mat.tint = _tint(p.get("$color")) or _tint(p.get("$color2"))
        return mat

    def _load(self, name, max_size):
        name = name.replace("\\", "/").lower().strip("/")
        if name.endswith(".vtf"):
            name = name[:-4]
        raw = self.fs.read("materials/" + name + ".vtf")
        if raw is None:
            return None
        try:
            return vtf.decode(raw, max_size).copy()
        except (ValueError, KeyError, IndexError, struct.error) as err:
            self.log("Texture %s could not be decoded (%s)" % (name, err))
            return None

    def _add_detail(self, img, mat):
        """Bake the close-up detail layer into the base picture."""
        name, scale, strength, mode = mat.detail
        det = self._load(name, 1024) if mode in (0, 1, 2) and strength > 0 else None
        times = int(round(scale))
        if det is None or times < 1 or times > 16:
            return
        h, w = img.shape[:2]
        size = (max(1, w // times), max(1, h // times))
        small = np.asarray(Image.fromarray(det, "RGBA").resize(size, Image.BOX if det.shape[1] > size[0] else Image.BILINEAR))
        tile = np.tile(small, (times + 1, times + 1, 1))[:h, :w].astype(np.float32)
        base = img[:, :, :3].astype(np.float32)
        if mode == 0:
            # The shader does this on linear light, so soften it for a gamma picture.
            out = base * np.maximum(1 + (tile[:, :, :3] / 127.5 - 1) * strength, 0) ** (1 / 2.2)
        elif mode == 1:
            out = base + tile[:, :, :3] * strength
        else:
            k = tile[:, :, 3:4] / 255 * strength
            out = base * (1 - k) + tile[:, :, :3] * k
        img[:, :, :3] = np.clip(out, 0, 255)

    def blend_picture(self, mat, uvs, alphas, size):
        """Bake a two-texture displacement into one picture. The grids are (side, side)."""
        first, second = self.picture(mat, max_size=1024), self.picture(mat, second=True, max_size=1024)
        if first is None or second is None:
            return None
        side = alphas.shape[0]
        t = (np.arange(size) + 0.5) / size * (side - 1)
        i = np.minimum(t.astype(int), side - 2)
        f = t - i

        def spread(grid):
            g = grid.reshape(side, side, -1)
            fy, fx = f[:, None, None], f[None, :, None]
            a, b = g[i][:, i], g[i][:, i + 1]
            c, d = g[i + 1][:, i], g[i + 1][:, i + 1]
            return (a * (1 - fx) + b * fx) * (1 - fy) + (c * (1 - fx) + d * fx) * fy

        uv = spread(uvs)
        density = max(np.abs(np.diff(uv, axis=0)).max(), np.abs(np.diff(uv, axis=1)).max())

        def sample(img):
            h, w = img.shape[:2]
            shrink = max(1.0, density * max(w, h))
            if shrink > 1.3:
                w, h = max(4, int(w / shrink)), max(4, int(h / shrink))
                img = np.asarray(Image.fromarray(img, "RGBA").resize((w, h), Image.BOX))
            x, y = uv[..., 0] * w - 0.5, uv[..., 1] * h - 0.5
            x0, y0 = np.floor(x).astype(int), np.floor(y).astype(int)
            fx, fy = (x - x0)[..., None], (y - y0)[..., None]
            px = lambda yy, xx: img[yy % h, xx % w].astype(np.float32)
            return (px(y0, x0) * (1 - fx) + px(y0, x0 + 1) * fx) * (1 - fy) + \
                (px(y0 + 1, x0) * (1 - fx) + px(y0 + 1, x0 + 1) * fx) * fy

        k = spread(alphas)[..., 0] / 255
        shape = self._load(mat.modulate, 1024) if mat.modulate else None
        if shape is not None:
            m = sample(shape) / 255
            lo, hi = np.clip(m[..., 1] - m[..., 0], 0, 1), np.clip(m[..., 1] + m[..., 0], 0, 1)
            z = np.clip((k - lo) / np.maximum(hi - lo, 1e-3), 0, 1)
            k = z * z * (3 - 2 * z)
        k = k[..., None]
        out = sample(first) * (1 - k) + sample(second) * k
        out[..., 3] = 255
        return np.clip(out + 0.5, 0, 255).astype(np.uint8)

    def normal_map(self, mat, max_size=1024):
        """Normal map in Roblox's convention (green points up), or None."""
        if not mat.bump or mat.water:
            return None
        img = self._load(mat.bump, max_size)
        if img is None:
            return None
        v = img[:, :, :3].astype(np.float32) / 255
        if mat.ssbump:  # brightness from three directions instead of a direction
            basis = np.array([[0.81649658, 0, 0.57735027], [-0.40824829, 0.70710677, 0.57735027],
                              [-0.40824829, -0.70710677, 0.57735027]], np.float32)
            n = v @ basis
            n /= np.maximum(np.linalg.norm(n, axis=2, keepdims=True), 1e-4)
        else:
            n = v * 2 - 1
        if np.abs(n[:, :, :2]).mean() < 0.004:
            return None  # completely flat
        n[:, :, 1] *= -1
        img[:, :, :3] = np.clip((n + 1) * 127.5 + 0.5, 0, 255)
        img[:, :, 3] = 255
        return img

    def sky_face(self, name, max_size=1024):
        """One square picture of a sky box."""
        shader, p = self._params("materials/skybox/" + name.lower() + ".vmt")
        img = None
        for key in ("$basetexture", "$hdrbasetexture"):
            if p and p.get(key) and img is None:
                img = self._load(p[key], max_size)
        if img is None:
            img = self._load("skybox/" + name.lower(), max_size)
        if img is None:
            return None
        h, w = img.shape[:2]
        if h < w:  # the lower half of a side is often left out
            img = np.concatenate([img, np.repeat(img[-1:], w - h, axis=0)])
        img[:, :, 3] = 255
        return img

    def picture(self, mat, second=False, max_size=1024):
        """RGBA array for a material, or None when it cannot be found."""
        base = mat.base2 if second and mat.base2 else mat.base
        if not base:
            return None
        img = self._load(base, max_size)
        if img is None:
            return None
        if mat.detail:
            self._add_detail(img, mat)
        over = self._load(mat.second, max_size) if mat.second else None
        if over is not None:
            over = np.asarray(Image.fromarray(over, "RGBA").resize((img.shape[1], img.shape[0])))
            img = (img.astype(np.uint16) * over // 255).astype(np.uint8)
        if mat.tint:
            img[:, :, :3] = (img[:, :, :3] * np.array(mat.tint)).astype(np.uint8)
        if mat.mode == "additive":  # black means invisible
            glow = img[:, :, :3].max(axis=2)
            rgb = img[:, :, :3].astype(np.float32) * (255 / np.maximum(glow, 1))[..., None]
            img[:, :, :3] = np.where(glow[..., None] > 0, np.clip(rgb, 0, 255), 255)
            img[:, :, 3] = (glow * 0.5).astype(np.uint8)
        elif mat.mode == "modulate":  # mid grey means invisible
            lum = img[:, :, :3].astype(np.int32).mean(axis=2)
            img[:, :, 3] = np.clip((127 - lum) * 2, 0, 255)
            img[:, :, :3] = 0
        elif mat.mode == "opaque":
            img[:, :, 3] = 255
        return img
