"""Procedural, seamless Islamic geometric pattern textures (8-fold star tessellation).

Generated with Pillow so Blender scenes can use them as image textures. Each pattern is
written as a colour map plus a height map (for bump / relief).
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from .core import ROOT, settings

ASSETS = ROOT / "blender" / "assets" / "patterns"


def _hex(c: str) -> tuple[int, int, int]:
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def _star(cx: float, cy: float, r_out: float, r_in: float, points: int = 8, rot: float = 0.0):
    pts = []
    for i in range(points * 2):
        r = r_out if i % 2 == 0 else r_in
        a = rot + math.pi * i / points
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def _octagon(cx, cy, r, rot=math.pi / 8):
    return [(cx + r * math.cos(rot + i * math.pi / 4), cy + r * math.sin(rot + i * math.pi / 4)) for i in range(8)]


def make_star_tile(name: str, size: int = 1024, field: str = "emerald", star: str = "beige",
                   line: str = "gold", accent: str = "sandstone", line_w: float = 0.018) -> tuple[Path, Path]:
    """A seamless tile: 8-pointed stars at the centre and corners, linked by interlaced bands."""
    pal = settings()["palette"]
    ASSETS.mkdir(parents=True, exist_ok=True)
    s = size
    S = 4  # supersampling for smooth edges
    W = s * S
    col = Image.new("RGB", (W, W), _hex(pal[field]))
    hgt = Image.new("L", (W, W), 60)
    dc, dh = ImageDraw.Draw(col), ImageDraw.Draw(hgt)
    lw = max(2, int(W * line_w))
    centres = [(W / 2, W / 2)] + [(x, y) for x in (0, W) for y in (0, W)]
    mids = [(W / 2, 0), (W / 2, W), (0, W / 2), (W, W / 2)]
    r_out = W * 0.31
    r_in = r_out * math.cos(math.pi / 4) / math.cos(math.pi / 8)  # classic khatam (two squares)
    # Connecting octagonal rosettes at the edge midpoints (small, accent coloured)
    for (cx, cy) in mids:
        o = _octagon(cx, cy, W * 0.13)
        dc.polygon(o, fill=_hex(pal[accent]))
        dh.polygon(o, fill=110)
    # Large stars
    for (cx, cy) in centres:
        st = _star(cx, cy, r_out, r_in)
        dc.polygon(st, fill=_hex(pal[star]))
        dh.polygon(st, fill=150)
        inner = _star(cx, cy, r_out * 0.62, r_in * 0.62)
        dc.polygon(inner, fill=_hex(pal[accent]))
        dh.polygon(inner, fill=130)
        oc = _octagon(cx, cy, r_out * 0.28)
        dc.polygon(oc, fill=_hex(pal[field]))
        dh.polygon(oc, fill=90)
    # Interlace bands: outline every shape + diagonal strap lines between stars
    shapes = []
    for (cx, cy) in centres:
        shapes += [_star(cx, cy, r_out, r_in), _star(cx, cy, r_out * 0.62, r_in * 0.62),
                   _octagon(cx, cy, r_out * 0.28)]
    shapes += [_octagon(cx, cy, W * 0.13) for (cx, cy) in mids]
    for shp in shapes:
        dc.line(shp + [shp[0]], fill=_hex(pal[line]), width=lw, joint="curve")
        dh.line(shp + [shp[0]], fill=230, width=lw, joint="curve")
    col = col.resize((s, s), Image.LANCZOS)
    hgt = hgt.filter(ImageFilter.GaussianBlur(S * 1.5)).resize((s, s), Image.LANCZOS)
    cp, hp = ASSETS / f"{name}_color.png", ASSETS / f"{name}_height.png"
    col.save(cp)
    hgt.save(hp)
    return cp, hp


def ensure_patterns() -> dict[str, tuple[Path, Path]]:
    specs = {
        "emerald_star": dict(field="emerald", star="beige", line="gold", accent="sandstone"),
        "sand_star": dict(field="sandstone", star="beige", line="gold", accent="soft_white"),
        "midnight_star": dict(field="midnight", star="emerald", line="gold", accent="midnight"),
        "plaster_relief": dict(field="beige", star="soft_white", line="sandstone", accent="beige", line_w=0.012),
    }
    out = {}
    for name, kw in specs.items():
        cp, hp = ASSETS / f"{name}_color.png", ASSETS / f"{name}_height.png"
        out[name] = (cp, hp) if cp.exists() and hp.exists() else make_star_tile(name, **kw)
    return out


if __name__ == "__main__":
    for k, v in ensure_patterns().items():
        print(k, v[0])
