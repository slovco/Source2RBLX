"""Valve texture (.vtf) decoder. Returns RGBA uint8 arrays."""
import struct

import numpy as np

# format id: (bytes per pixel, or bytes per 4x4 block as a negative number)
_SIZES = {0: 4, 1: 4, 2: 3, 3: 3, 4: 2, 5: 1, 6: 2, 8: 1, 9: 3, 10: 3, 11: 4, 12: 4, 13: -8, 14: -16, 15: -16,
          16: 4, 17: 2, 18: 2, 19: 2, 20: -8, 21: 2, 22: 2, 23: 4, 24: 8, 25: 8, 26: 4}


def _bytes_for(fmt, w, h):
    size = _SIZES[fmt]
    if size < 0:
        return max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * -size
    return w * h * size


def _expand565(c):
    r = ((c >> 11) & 31).astype(np.uint16)
    g = ((c >> 5) & 63).astype(np.uint16)
    b = (c & 31).astype(np.uint16)
    return np.stack([(r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)], axis=-1)


def _dxt(data, w, h, fmt):
    bw, bh = max(1, (w + 3) // 4), max(1, (h + 3) // 4)
    n = bw * bh
    wide = fmt in (14, 15)
    raw = np.frombuffer(data, np.uint8, n * (16 if wide else 8)).reshape(n, -1)
    col = raw[:, 8:] if wide else raw
    c0 = col[:, 0].astype(np.uint16) | (col[:, 1].astype(np.uint16) << 8)
    c1 = col[:, 2].astype(np.uint16) | (col[:, 3].astype(np.uint16) << 8)
    a, b = _expand565(c0), _expand565(c1)
    pal = np.zeros((n, 4, 4), np.uint16)
    pal[:, :, 3] = 255
    pal[:, 0, :3], pal[:, 1, :3] = a, b
    four = (c0 > c1)[:, None] | wide
    pal[:, 2, :3] = np.where(four, (2 * a + b) // 3, (a + b) // 2)
    pal[:, 3, :3] = np.where(four, (a + 2 * b) // 3, 0)
    if not wide:
        pal[:, 3, 3] = np.where(four[:, 0], 255, 0)
    bits = col[:, 4].astype(np.uint32) | (col[:, 5].astype(np.uint32) << 8) | \
        (col[:, 6].astype(np.uint32) << 16) | (col[:, 7].astype(np.uint32) << 24)
    idx = (bits[:, None] >> (np.arange(16, dtype=np.uint32) * 2)) & 3
    px = pal[np.arange(n)[:, None], idx].astype(np.uint8)
    if fmt == 14:
        nib = np.stack([raw[:, :8] & 15, raw[:, :8] >> 4], axis=-1).reshape(n, 16)
        px[:, :, 3] = nib * 17
    elif fmt == 15:
        a0, a1 = raw[:, 0].astype(np.int32), raw[:, 1].astype(np.int32)
        table = np.zeros((n, 8), np.int32)
        table[:, 0], table[:, 1] = a0, a1
        big = a0 > a1
        for i in range(1, 7):
            table[:, i + 1] = np.where(big, ((7 - i) * a0 + i * a1) // 7, ((5 - i) * a0 + i * a1) // 5 if i < 5 else 0)
        table[:, 7] = np.where(big, table[:, 7], 255)
        abits = np.zeros(n, np.uint64)
        for i in range(6):
            abits |= raw[:, 2 + i].astype(np.uint64) << np.uint64(8 * i)
        ai = (abits[:, None] >> (np.arange(16, dtype=np.uint64) * np.uint64(3))) & np.uint64(7)
        px[:, :, 3] = table[np.arange(n)[:, None], ai.astype(np.int64)]
    return px.reshape(bh, bw, 4, 4, 4).transpose(0, 2, 1, 3, 4).reshape(bh * 4, bw * 4, 4)[:h, :w]


def _unpack(data, w, h, fmt):
    if _SIZES[fmt] < 0:
        return _dxt(data, w, h, fmt)
    n = w * h
    out = np.full((n, 4), 255, np.uint8)
    if fmt in (24, 25):
        if fmt == 24:
            lin = np.nan_to_num(np.frombuffer(data, np.float16, n * 4).reshape(n, 4).astype(np.float32))
        else:  # HDR integers use 4.12 fixed point
            lin = np.frombuffer(data, np.uint16, n * 4).reshape(n, 4) / 4096.0
        out[:, :3] = np.clip(np.clip(lin[:, :3], 0, 1) ** (1 / 2.2) * 255, 0, 255)
        return out.reshape(h, w, 4)
    size = _SIZES[fmt]
    if size == 2 and fmt not in (6, 22):
        v = np.frombuffer(data, np.uint16, n)
        if fmt in (4, 17):
            rgb = _expand565(v)
            out[:, :3] = rgb if fmt == 17 else rgb[:, ::-1]
        elif fmt == 19:
            for i, shift in enumerate((8, 4, 0, 12)):
                out[:, i] = ((v >> shift) & 15) * 17
        else:
            for i, shift in enumerate((10, 5, 0)):
                c = (v >> shift) & 31
                out[:, i] = (c << 3) | (c >> 2)
            if fmt == 21:
                out[:, 3] = (v >> 15) * 255
        return out.reshape(h, w, 4)
    raw = np.frombuffer(data, np.uint8, n * size).reshape(n, size)
    order = {0: (0, 1, 2, 3), 1: (3, 2, 1, 0), 2: (0, 1, 2), 3: (2, 1, 0), 9: (0, 1, 2), 10: (2, 1, 0),
             11: (1, 2, 3, 0), 12: (2, 1, 0, 3), 16: (2, 1, 0), 5: (0, 0, 0), 6: (0, 0, 0, 1),
             22: (0, 1), 23: (0, 1, 2, 3), 26: (0, 1, 2)}
    if fmt == 8:
        out[:, 3] = raw[:, 0]
    else:
        for i, src in enumerate(order[fmt]):
            out[:, i] = raw[:, src]
    return out.reshape(h, w, 4)


def decode(data, max_size=1024):
    """Decode the largest mip no bigger than max_size, first frame."""
    if data[:4] != b"VTF\0":
        raise ValueError("not a VTF file")
    minor = struct.unpack_from("<I", data, 8)[0]
    header = struct.unpack_from("<I", data, 12)[0]
    w, h, flags, frames, first = struct.unpack_from("<HHIHH", data, 16)
    fmt, mips, low_fmt, lw, lh = struct.unpack_from("<iBiBB", data, 52)
    if fmt not in _SIZES:
        raise ValueError("unsupported VTF pixel format %d" % fmt)
    depth = max(1, struct.unpack_from("<H", data, 63)[0]) if minor >= 2 else 1
    start = None
    if minor >= 3:
        count = struct.unpack_from("<I", data, 68)[0]
        for i in range(min(count, 32)):
            tag, off = struct.unpack_from("<II", data, 80 + 8 * i)
            if tag & 0xFFFFFF == 0x30:
                start = off
    if start is None:
        start = header + (_bytes_for(low_fmt, lw, lh) if low_fmt in _SIZES and lw and lh else 0)
    faces = 1
    if flags & 0x4000:
        faces = 7 if minor < 5 and first != 0xFFFF else 6
    frames, mips = max(1, frames), max(1, mips)
    want = 0
    while want < mips - 1 and max(w >> want, h >> want) > max_size:
        want += 1
    pos = start
    for level in range(mips - 1, want, -1):
        mw, mh, md = max(1, w >> level), max(1, h >> level), max(1, depth >> level)
        pos += _bytes_for(fmt, mw, mh) * frames * faces * md
    mw, mh = max(1, w >> want), max(1, h >> want)
    size = _bytes_for(fmt, mw, mh)
    if pos + size > len(data):
        raise ValueError("truncated VTF")
    return _unpack(data[pos:pos + size], mw, mh, fmt)
