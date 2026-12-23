"""Generated images (tray icon, phone icon)."""
import io

from PIL import Image, ImageDraw


def make_icon(size=512, dot=False):
    k = size / 512
    img = Image.new("RGBA", (size, size), (14, 17, 22, 255))
    d = ImageDraw.Draw(img)
    r = lambda *v: tuple(x * k for x in v)
    d.rounded_rectangle(r(96, 120, 416, 330), 28 * k, outline=(90, 209, 196), width=max(2, int(22 * k)))
    d.rounded_rectangle(r(216, 350, 296, 390), 8 * k, fill=(90, 209, 196))
    d.rounded_rectangle(r(170, 392, 342, 416), 12 * k, fill=(90, 209, 196))
    d.polygon([(x * k, y * k) for x, y in
               [(250, 190), (250, 300), (280, 272), (306, 330), (330, 318), (304, 262), (344, 258)]],
              fill=(255, 255, 255), outline=(14, 17, 22))
    if dot:  # red "someone is connected" badge
        d.ellipse(r(330, 20, 492, 182), fill=(229, 72, 77), outline=(255, 255, 255), width=max(2, int(10 * k)))
    return img


def icon_png():
    buf = io.BytesIO()
    make_icon(512).convert("RGB").save(buf, "PNG")
    return buf.getvalue()
