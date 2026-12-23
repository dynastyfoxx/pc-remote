"""Screen capture (mss) with the mouse pointer drawn on top. Tuned for speed:
no big copies, cheap change detection, JPEG only when something changed."""
import io
import threading
import zlib
from concurrent.futures import ThreadPoolExecutor

import mss
import numpy as np
from PIL import Image, ImageDraw

import inputctl

_local = threading.local()
EXEC = ThreadPoolExecutor(max_workers=2)   # thread-local mss handles let 2 devices stream without halving FPS
CURSOR = [(0, 0), (0, 17), (4, 13), (8, 20), (11, 19), (7, 12), (12, 12)]


def _sct(refresh=False):
    s = getattr(_local, "sct", None)
    if s is None or refresh:
        if s is not None:
            try:
                s.close()
            except Exception:
                pass
        s = _local.sct = mss.mss()
    return s


def monitors():
    out = []
    for i, m in enumerate(_sct(refresh=True).monitors):      # refresh: picks up plugged/unplugged screens
        out.append({"i": i, "left": m["left"], "top": m["top"], "width": m["width"], "height": m["height"],
                    "label": "كل الشاشات" if i == 0 else f"شاشة {i}"})
    return out


def _pick(sct, index):
    mons = sct.monitors
    return mons[index] if 0 <= index < len(mons) else mons[1 if len(mons) > 1 else 0]


def _draw(img, mon, scale):
    cx, cy = inputctl.cursor_pos()
    px, py = (cx - mon["left"]) * scale, (cy - mon["top"]) * scale
    k = max(1.0, img.width / 1000)
    ImageDraw.Draw(img).polygon([(px + x * k, py + y * k) for x, y in CURSOR],
                                fill=(255, 255, 255), outline=(0, 0, 0))
    return cx, cy


def _fast_hash(rows):
    # Strided zero-copy sample: ~10x faster than copying every 4th full row
    sample = np.ascontiguousarray(rows[::8, ::16])
    return zlib.crc32(sample)


def grab(index, width, quality, prev):
    """-> (jpeg bytes or None when nothing changed, token for the next call)"""
    sct = _sct()
    mon = _pick(sct, index)
    shot = sct.grab(mon)
    raw = shot.raw                                            # bytearray: no copy (shot.bgra copies 8-30 MB)
    rows = np.frombuffer(raw, dtype=np.uint8).reshape(shot.height, shot.width * 4)
    cx, cy = inputctl.cursor_pos()
    token = (_fast_hash(rows), cx, cy)
    if token == prev:
        return None, token
    img = Image.frombuffer("RGB", shot.size, raw, "raw", "BGRX", 0, 1)
    scale = 1.0
    if img.width > width:
        scale = width / img.width
        img = img.resize((width, max(1, int(img.height * scale))), Image.BILINEAR, reducing_gap=2.0)
    _draw(img, mon, scale)
    buf = getattr(_local, "buf", None)
    if buf is None:
        buf = _local.buf = io.BytesIO()
    else:
        buf.seek(0)
        buf.truncate(0)
    # Use 4:4:4 chroma subsampling on high quality for razor-sharp Arabic/code text
    sub = 0 if quality >= 80 else 2
    img.save(buf, "JPEG", quality=quality, subsampling=sub, optimize=False)
    return buf.getvalue(), token


def shot(index, quality=92):
    """Full-resolution screenshot (JPEG) for saving on the phone."""
    sct = _sct()
    mon = _pick(sct, index)
    s = sct.grab(mon)
    img = Image.frombuffer("RGB", s.size, s.raw, "raw", "BGRX", 0, 1)
    _draw(img, mon, 1.0)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return buf.getvalue()
