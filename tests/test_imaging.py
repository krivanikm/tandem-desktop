import io

from PIL import Image

from tandem import imaging


def make_png(width: int, height: int, color=(255, 255, 255)) -> bytes:
    img = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def decode(png: bytes) -> Image.Image:
    return Image.open(io.BytesIO(png))


def test_mask_png_scale_and_origin():
    png = make_png(200, 100)
    masked = imaging.mask_png(png, [(120, 60, 40, 20)], (100, 50), 0.5)
    img = decode(masked).convert("RGB")
    assert img.size == (200, 100)
    assert img.getpixel((0, 0)) == (255, 255, 255)
    assert img.getpixel((9, 4)) == (255, 255, 255)
    assert img.getpixel((10, 5)) == (0, 0, 0)
    assert img.getpixel((29, 14)) == (0, 0, 0)
    assert img.getpixel((30, 5)) == (255, 255, 255)
    assert img.getpixel((10, 15)) == (255, 255, 255)
    assert img.getpixel((0, 20)) == (255, 255, 255)


def test_mask_png_clips_outside_image():
    png = make_png(100, 50)
    masked = imaging.mask_png(png, [(-10, -10, 30, 30), (80, 40, 40, 40), (200, 200, 10, 10)], (0, 0), 1.0)
    img = decode(masked).convert("RGB")
    assert img.size == (100, 50)
    assert img.getpixel((0, 0)) == (0, 0, 0)
    assert img.getpixel((19, 19)) == (0, 0, 0)
    assert img.getpixel((20, 20)) == (255, 255, 255)
    assert img.getpixel((99, 49)) == (0, 0, 0)
    assert img.getpixel((79, 39)) == (255, 255, 255)


def test_downscale_png():
    png = make_png(400, 200)
    out, scale = imaging.downscale_png(png, 100)
    assert scale == 0.25
    img = decode(out)
    assert img.size == (100, 50)


def test_downscale_png_no_upscale():
    png = make_png(50, 20)
    out, scale = imaging.downscale_png(png, 100)
    assert scale == 1.0
    assert out == png


def test_mask_png_half_pixel_covers_edges():
    png = make_png(80, 20)
    masked = imaging.mask_png(png, [(123, 0, 1, 20)], (0, 0), 0.5)
    img = decode(masked).convert("RGB")
    assert img.getpixel((61, 0)) == (0, 0, 0)
    assert img.getpixel((60, 0)) == (255, 255, 255)
    assert img.getpixel((62, 0)) == (255, 255, 255)
