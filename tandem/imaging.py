import io
import math

from PIL import Image, ImageDraw


def _to_png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def mask_png(png: bytes, rects: list[tuple[int, int, int, int]], origin: tuple[int, int], scale: float) -> bytes:
    img = Image.open(io.BytesIO(png))
    if img.mode not in ("RGB", "RGBA", "L"):
        img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
    if img.mode == "RGBA":
        fill = (0, 0, 0, 255)
    elif img.mode == "L":
        fill = 0
    else:
        fill = (0, 0, 0)
    width, height = img.size
    ox, oy = origin
    draw = ImageDraw.Draw(img)
    for x, y, w, h in rects:
        x0 = math.floor((x - ox) * scale)
        y0 = math.floor((y - oy) * scale)
        x1 = math.ceil((x + w - ox) * scale)
        y1 = math.ceil((y + h - oy) * scale)
        x0 = max(0, min(width, x0))
        y0 = max(0, min(height, y0))
        x1 = max(0, min(width, x1))
        y1 = max(0, min(height, y1))
        if x1 <= x0 or y1 <= y0:
            continue
        draw.rectangle([x0, y0, x1 - 1, y1 - 1], fill=fill)
    return _to_png(img)


def downscale_png(png: bytes, max_width: int) -> tuple[bytes, float]:
    img = Image.open(io.BytesIO(png))
    w, h = img.size
    if max_width <= 0 or w <= max_width:
        return png, 1.0
    scale = max_width / w
    new_h = max(1, int(round(h * scale)))
    resized = img.resize((max_width, new_h), Image.Resampling.LANCZOS)
    return _to_png(resized), scale
