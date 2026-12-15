"""Draws the app's pictures: a bold «В» knocked out of a disc.

    .venv/bin/python scripts/icons.py

icon-96.png is the notification badge: white on transparent, since Android draws it by its alpha alone.
icon-180/192/512.png are the app icon: an amber disc on the dark ground, small enough for a maskable icon's safe zone.
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

APP = Path(__file__).resolve().parent.parent / "watson" / "web" / "app"
FONTS = ["/usr/share/fonts/opentype/fira/FiraSans-Heavy.otf", "/usr/share/fonts/opentype/fira/FiraSans-ExtraBold.otf",
         "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
GROUND, AMBER = (14, 15, 22, 255), (255, 180, 84, 255)
SCALE = 8  # drawn this many times larger, then shrunk: smooth edges


def mark(size: int, disc: float, letter: float) -> Image.Image:
    """The mark alone, as an alpha mask: a disc `disc` of the size across, with a «В» `letter` of the disc high cut out."""
    big = size * SCALE
    mask = Image.new("L", (big, big), 0)
    draw = ImageDraw.Draw(mask)
    r = big * disc / 2
    draw.ellipse((big / 2 - r, big / 2 - r, big / 2 + r, big / 2 + r), fill=255)
    font_path = next(p for p in FONTS if Path(p).exists())
    want = 2 * r * letter  # the height of the letter's ink
    font = ImageFont.truetype(font_path, 100)
    left, top, right, bottom = font.getbbox("В")
    font = ImageFont.truetype(font_path, round(100 * want / (bottom - top)))
    left, top, right, bottom = font.getbbox("В")
    x = big / 2 - (left + right) / 2 + (right - left) * 0.03  # a hair right: the bowls weigh the letter that way
    y = big / 2 - (top + bottom) / 2
    draw.text((x, y), "В", font=font, fill=0)
    return mask.resize((size, size), Image.LANCZOS)


def badge(size: int = 96) -> Image.Image:
    img = Image.new("RGBA", (size, size), (255, 255, 255, 0))
    img.putalpha(mark(size, disc=0.92, letter=0.56))
    return img


def icon(size: int) -> Image.Image:
    img = Image.new("RGBA", (size, size), GROUND)
    img.paste(Image.new("RGBA", (size, size), AMBER), (0, 0), mark(size, disc=0.66, letter=0.56))
    return img.convert("RGB")


if __name__ == "__main__":
    badge().save(APP / "icon-96.png", optimize=True)
    for size in (180, 192, 512):
        icon(size).save(APP / f"icon-{size}.png", optimize=True)
