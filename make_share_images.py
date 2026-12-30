"""Draw the pictures links to the site show in Telegram and social networks: static/images/share/.

default.png is for the pages without a picture of their own, MMYYYY.png for a month's research, with its main
figures. Only missing pictures are drawn; --all draws every one again.
Run by .github/workflows/sync-sheet.yml, so a new month needs no manual work. Needs Pillow, the site itself does not.
By hand: python make_share_images.py
"""
from __future__ import annotations

import sys

from PIL import Image, ImageDraw, ImageFont

import run_site
from research import MONTHS_RU, STATIC_DIR, published

SIZE = (1200, 630)
LEFT = 72
WHITE, SOFT, GOLD = "#ffffff", "#cfc8dc", "#ffc857"


def font(alphabet: str, size: int, weight: int) -> ImageFont.FreeTypeFont:
    f = ImageFont.truetype(str(STATIC_DIR / "fonts" / f"raleway-{alphabet}.woff2"), size)
    f.set_variation_by_axes([weight])
    return f


def write(draw: ImageDraw.ImageDraw, x: float, y: float, text: str, size: int, weight: int, fill: str) -> float:
    """One line with its baseline at y. The site's font is split by alphabet, so the line goes letter by letter."""
    fonts = {a: font(a, size, weight) for a in ("cyrillic", "latin")}
    for part in run_site.re.findall(r"[А-Яа-яЁё]+|[^А-Яа-яЁё]+", text):
        f = fonts["cyrillic" if run_site.re.match("[А-Яа-яЁё]", part) else "latin"]
        draw.text((x, y), part, font=f, fill=fill, anchor="ls")
        x += f.getlength(part)
    return x


def background() -> Image.Image:
    top, bottom = (0x3f, 0x34, 0x50), (0x1c, 0x17, 0x25)
    image = Image.new("RGB", SIZE)
    draw = ImageDraw.Draw(image)
    for y in range(SIZE[1]):
        k = y / SIZE[1]
        draw.line((0, y, SIZE[0], y), fill=tuple(round(a + (b - a) * k) for a, b in zip(top, bottom)))
    logo = Image.open(STATIC_DIR / "images" / "logo-white.avif").convert("RGBA").resize((384, 228))
    image.paste(logo, (SIZE[0] - LEFT - 384, 60), logo)
    write(draw, LEFT, 104, "MEDIANA RESEARCH", 30, 800, WHITE)
    return image


def default_picture() -> Image.Image:
    image = background()
    draw = ImageDraw.Draw(image)
    write(draw, LEFT, 370, "Рынок алготрейдинга", 76, 800, WHITE)
    write(draw, LEFT, 456, "криптовалют", 76, 800, WHITE)
    write(draw, LEFT, 540, "Исследования и открытые данные с 2021 года", 34, 600, GOLD)
    return image


def month_picture(year: str, month: str) -> Image.Image:
    image = background()
    draw = ImageDraw.Draw(image)
    write(draw, LEFT, 306, f"{MONTHS_RU[int(month) - 1].capitalize()} {year}", 84, 800, WHITE)
    write(draw, LEFT, 362, "Рынок алготрейдинга криптовалют", 34, 600, SOFT)
    x = LEFT
    for name, value in run_site.research_figures(year, month):
        end = write(draw, x, 500, value, 58, 800, GOLD)
        x = max(end, write(draw, x, 548, name, 24, 600, SOFT)) + 56
    return image


def main() -> int:
    folder = run_site.SHARE_DIR
    folder.mkdir(exist_ok=True)
    pictures = {"default": default_picture}
    for r in published():
        pictures[r.month + r.year] = lambda r=r: month_picture(r.year, r.month)
    drawn = 0
    for name, picture in pictures.items():
        path = folder / f"{name}.png"
        if path.is_file() and "--all" not in sys.argv:
            continue
        picture().quantize(128, dither=Image.Dither.NONE).save(path, optimize=True)
        drawn += 1
    print(f"share pictures: {drawn} drawn, {len(pictures)} in all")
    return 0


if __name__ == "__main__":
    sys.exit(main())
