"""App & tray icons: prefers the real custom BridgeOne icon.png, falls back to procedural icon."""
import io
from pathlib import Path

from PIL import Image, ImageDraw


def _find_icon_png():
    import config
    for cand in (
        config.resource("icon.png"),
        Path(__file__).parent / "icon.png",
        Path(__file__).parent / "assets_icons" / "win_icon.png",
    ):
        try:
            if cand.exists():
                return cand
        except Exception:
            pass
    return None


def make_icon(size=512, dot=False):
    src = _find_icon_png()
    if src is not None:
        try:
            img = Image.open(src).convert("RGBA").resize((size, size), Image.LANCZOS)
        except Exception:
            img = None
    else:
        img = None

    if img is None:
        k = size / 512
        img = Image.new("RGBA", (size, size), (10, 16, 32, 255))
        d = ImageDraw.Draw(img)
        r = lambda *v: tuple(x * k for x in v)
        d.rounded_rectangle(r(96, 120, 416, 330), 28 * k, outline=(56, 189, 248), width=max(2, int(22 * k)))
        d.rounded_rectangle(r(216, 350, 296, 390), 8 * k, fill=(56, 189, 248))
        d.rounded_rectangle(r(170, 392, 342, 416), 12 * k, fill=(56, 189, 248))

    if dot:  # red "someone is connected" badge
        k = size / 512
        d = ImageDraw.Draw(img)
        d.ellipse((330 * k, 20 * k, 492 * k, 182 * k), fill=(229, 72, 77), outline=(255, 255, 255), width=max(2, int(10 * k)))
    return img


def icon_png():
    buf = io.BytesIO()
    make_icon(512).convert("RGB").save(buf, "PNG")
    return buf.getvalue()
