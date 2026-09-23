"""Generate the PWA icons.

Run from the project root when the icon design changes:
    ./.venv/bin/python scripts/make_icons.py

Kept as a script (rather than committed binaries only) so the icons can be
regenerated rather than hand-edited. Output goes to frontend/public/, which Vite
serves from the site root.
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parent.parent / "frontend" / "public"
BACKGROUND = "#171a21"      # matches --panel
FOREGROUND = "#34d399"      # matches --green
# Most macOS faces (Arial, Arial Unicode) lack U+20B9 and silently render a
# .notdef box, so pick from fonts verified to carry the rupee sign.
FONT_CANDIDATES = [
    "/System/Library/Fonts/HelveticaNeue.ttc",
    "/System/Library/Fonts/Helvetica.ttc",
    "/System/Library/Fonts/Kohinoor.ttc",
]

SIZES = {"icon-192.png": 192, "icon-512.png": 512, "apple-touch-icon.png": 180}


def load_font(px: int) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        try:
            font = ImageFont.truetype(path, px)
        except OSError:
            continue
        if _has_glyph(font, "₹"):
            return font
    raise SystemExit("No installed font renders the rupee sign (U+20B9).")


def _has_glyph(font: ImageFont.FreeTypeFont, ch: str) -> bool:
    """PIL reports a bbox even for .notdef, so compare against a character the
    font certainly lacks."""
    def bitmap(c):
        img = Image.new("L", (font.size * 2, font.size * 2), 0)
        ImageDraw.Draw(img).text((5, 5), c, font=font, fill=255)
        return img.tobytes()
    return bitmap(ch) not in (bitmap("\ue000"), bitmap(" "))


def draw_icon(size: int) -> Image.Image:
    image = Image.new("RGB", (size, size), BACKGROUND)
    draw = ImageDraw.Draw(image)

    # Rounded-square plate so the glyph doesn't sit on a bare edge.
    inset = size * 0.08
    draw.rounded_rectangle(
        [inset, inset, size - inset, size - inset],
        radius=size * 0.18,
        outline=FOREGROUND,
        width=max(2, int(size * 0.035)),
    )

    font = load_font(int(size * 0.52))
    left, top, right, bottom = draw.textbbox((0, 0), "₹", font=font)
    draw.text(
        ((size - (right - left)) / 2 - left, (size - (bottom - top)) / 2 - top),
        "₹",
        font=font,
        fill=FOREGROUND,
    )
    return image


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for name, size in SIZES.items():
        draw_icon(size).save(OUT / name)
        print(f"wrote {OUT / name} ({size}x{size})")
