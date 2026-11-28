"""Synthetic screen-share frames for keyframe tests and evals."""

from __future__ import annotations

from PIL import Image, ImageDraw


def slide(n: int, size: tuple[int, int] = (1280, 720), *, scroll: int = 0) -> Image.Image:
    img = Image.new("RGB", size, ((n * 67) % 255, (n * 131) % 255, (n * 29) % 255))
    d = ImageDraw.Draw(img)
    d.rectangle((60, 60 - scroll, 900, 180 - scroll), fill=(255, 255, 255) if n % 2 else (0, 0, 0))
    for i in range(n + 3):
        x, y = 80 + (i * 197) % 1000, 260 + (i * 113) % 380 - scroll
        d.rectangle((x, y, x + 60 + (i * 41) % 180, y + 50), fill=((i * 90) % 255, 40, 200))
    return img


def jitter(img: Image.Image, amount: int = 2) -> Image.Image:
    """Same slide with tiny noise (compression / scaling artefacts)."""
    out = img.copy()
    px = out.load()
    for x in range(0, out.width, 97):
        for y in range(0, out.height, 89):
            r, g, b = px[x, y]
            px[x, y] = (min(255, r + amount), g, b)
    return out


def with_log_lines(img: Image.Image, n: int = 3) -> Image.Image:
    out = img.copy()
    d = ImageDraw.Draw(out)
    for i in range(n):
        d.text((100, 420 + 14 * i), "ERROR asset closed duration_delta_s=1080", fill=(255, 255, 255))
    return out


def cursor(img: Image.Image, x: int, y: int) -> Image.Image:
    out = img.copy()
    ImageDraw.Draw(out).polygon([(x, y), (x, y + 18), (x + 5, y + 13), (x + 12, y + 13)], fill=(255, 255, 255))
    return out
