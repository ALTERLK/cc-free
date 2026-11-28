#!/usr/bin/env python3
"""make_icon.py - draws cc-free's app icon (the open ring + dot of the sidebar brand mark on a paper-coloured tile).

    python -I -X utf8 E:\\cc-free\\gui\\tools\\make_icon.py

Writes gui\\web\\icon.svg (page / window icon) and gui\\web\\icon.ico (desktop shortcut; 16-256 px). Needs Pillow - only to
regenerate the files; nothing at runtime uses this script. Geometry is in a 64-unit box so the SVG and the ICO match."""
import math
import os

from PIL import Image, ImageDraw

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
TILE, INK = "#F4EFE6", "#C15F3C"
RING_R, RING_W = 18.0, 6.0                  # ring radius / stroke width (64-unit box, centre 32,32)
START, SWEEP = -55.0, 254.6                 # degrees, clockwise from 3 o'clock (same arc as the sidebar mark)
DOT = (33.0, 32.0, 4.0)

SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
<rect x="2" y="2" width="60" height="60" rx="14" fill="{tile}"/>
<path d="{arc}" fill="none" stroke="{ink}" stroke-width="{w}" stroke-linecap="round"/>
<circle cx="{dx}" cy="{dy}" r="{dr}" fill="{ink}"/>
</svg>
"""


def arc_path():
    a0, a1 = math.radians(START), math.radians(START + SWEEP)
    x0, y0 = 32 + RING_R * math.cos(a0), 32 + RING_R * math.sin(a0)
    x1, y1 = 32 + RING_R * math.cos(a1), 32 + RING_R * math.sin(a1)
    large = 1 if SWEEP > 180 else 0
    return "M%.2f %.2fA%.1f %.1f 0 %d 1 %.2f %.2f" % (x0, y0, RING_R, RING_R, large, x1, y1)


def raster(size, ss=8):
    s = size * ss / 64.0
    im = Image.new("RGBA", (size * ss, size * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((2 * s, 2 * s, 62 * s, 62 * s), radius=14 * s, fill=TILE)
    r_out = (RING_R + RING_W / 2) * s
    c = 32 * s
    d.arc((c - r_out, c - r_out, c + r_out, c + r_out), START, START + SWEEP, fill=INK, width=int(round(RING_W * s)))
    for ang in (START, START + SWEEP):                                   # round caps
        a = math.radians(ang)
        x, y, rr = c + RING_R * s * math.cos(a), c + RING_R * s * math.sin(a), RING_W * s / 2
        d.ellipse((x - rr, y - rr, x + rr, y + rr), fill=INK)
    dx, dy, dr = (v * s for v in DOT)
    d.ellipse((dx - dr, dy - dr, dx + dr, dy + dr), fill=INK)
    return im.resize((size, size), Image.LANCZOS)


def main():
    with open(os.path.join(WEB, "icon.svg"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(SVG.format(tile=TILE, ink=INK, arc=arc_path(), w=RING_W, dx=DOT[0], dy=DOT[1], dr=DOT[2]))
    sizes = [16, 24, 32, 48, 64, 128, 256]
    big = raster(256)
    big.save(os.path.join(WEB, "icon.ico"), format="ICO", sizes=[(n, n) for n in sizes])
    big.save(os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon-preview.png"))
    print("wrote icon.svg, icon.ico (%s px) and tools\\icon-preview.png" % ", ".join(map(str, sizes)))


if __name__ == "__main__":
    main()
