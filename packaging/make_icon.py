"""Draws the app icon (packaging/app.ico): a music note on a navy tile."""
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent / "app.ico"
NAVY, CREAM = (44, 74, 110, 255), (246, 244, 239, 255)


def draw(size: int = 256) -> Image.Image:
    s = size / 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=int(48 * s), fill=NAVY)
    # two beamed eighth notes
    def head(cx, cy):
        d.ellipse([cx - 30 * s, cy - 22 * s, cx + 30 * s, cy + 22 * s], fill=CREAM)
    head(84 * s, 186 * s)
    head(176 * s, 166 * s)
    d.rectangle([108 * s, 62 * s, 120 * s, 186 * s], fill=CREAM)      # stem 1
    d.rectangle([200 * s, 44 * s, 212 * s, 166 * s], fill=CREAM)      # stem 2
    d.polygon([(108 * s, 62 * s), (212 * s, 44 * s), (212 * s, 76 * s), (108 * s, 94 * s)], fill=CREAM)  # beam
    return img


if __name__ == "__main__":
    big = draw(256)
    big.save(OUT, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    big.save(OUT.with_suffix(".png"))
    print(OUT)
