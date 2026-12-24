#!/usr/bin/env python3
"""Generate high-contrast multi-size Windows icon for Mihomo Stack.

Outputs:
  - launcher/assets/app.ico  (16, 32, 48, 64, 128, 256 px)
  - dist/icon-preview.png    (256x256 preview, gitignored)
"""

from __future__ import annotations

import math
import struct
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
ICO_PATH = ROOT / "launcher" / "assets" / "app.ico"
PREVIEW_PATH = ROOT / "dist" / "icon-preview.png"
SIZES = [16, 32, 48, 64, 128, 256]


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * max(0.0, min(1.0, t))


def make_gradient_bg(size: int) -> Image.Image:
    """Vibrant emerald -> teal -> electric cyan diagonal gradient."""
    # Top-left: bright emerald #10D48E, Mid: vivid teal #08B7A6, Bottom-right: bright azure #0EA5E9
    c0 = (16, 212, 142)
    c1 = (8, 183, 166)
    c2 = (14, 165, 233)

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    px = img.load()
    denom = max(1, (size - 1) * 2)
    for y in range(size):
        for x in range(size):
            t = (x + y) / denom
            if t < 0.5:
                u = t * 2.0
                r, g, b = lerp(c0[0], c1[0], u), lerp(c0[1], c1[1], u), lerp(c0[2], c1[2], u)
            else:
                u = (t - 0.5) * 2.0
                r, g, b = lerp(c1[0], c2[0], u), lerp(c1[1], c2[1], u), lerp(c1[2], c2[2], u)
            # Subtle radial sheen from upper-left to keep icon crisp and luminous
            dx = (x - size * 0.28) / (size * 0.72)
            dy = (y - size * 0.22) / (size * 0.72)
            glow = max(0.0, 1.0 - math.sqrt(dx * dx + dy * dy)) * 28.0
            px[x, y] = (
                int(min(255, r + glow)),
                int(min(255, g + glow)),
                int(min(255, b + glow)),
                255,
            )
    return img


def render_icon(target_size: int, compact: bool = False) -> Image.Image:
    """Render icon at 4x supersampling for crisp anti-aliased edges."""
    scale = 4
    s = max(target_size * scale, 512)
    bg = make_gradient_bg(s)

    # Rounded squircle mask with tiny outer margin so icon breathes on desktop
    pad = int(round(s * (0.04 if compact else 0.055)))
    radius = int(round(s * 0.225))
    mask = Image.new("L", (s, s), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle([pad, pad, s - 1 - pad, s - 1 - pad], radius=radius, fill=255)

    canvas = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    canvas.paste(bg, (0, 0), mask)

    # Crisp subtle white inner highlight rim (strictly clipped inside the squircle mask)
    border_w = max(2, int(round(s * 0.018)))
    rim_layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    rd = ImageDraw.Draw(rim_layer, "RGBA")
    rd.rounded_rectangle(
        [pad, pad, s - 1 - pad, s - 1 - pad],
        radius=radius,
        outline=(255, 255, 255, 115),
        width=border_w * 2,
    )
    rim_clipped = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    rim_clipped.paste(rim_layer, (0, 0), mask)
    canvas = Image.alpha_composite(canvas, rim_clipped)

    # Isometric cube parameters
    cx = s / 2.0
    cy = s / 2.0
    R = s * (0.355 if compact else 0.340)  # Cube vertex radius
    gap = s * (0.030 if compact else 0.021)  # Tight crisp gap between the 3 cube faces

    def hex_pt(angle_deg: float, rad: float) -> tuple[float, float]:
        a = math.radians(angle_deg)
        return (cx + math.cos(a) * rad, cy + math.sin(a) * rad)

    v_top = hex_pt(-90, R)
    v_tr = hex_pt(-30, R)
    v_br = hex_pt(30, R)
    v_bot = hex_pt(90, R)
    v_bl = hex_pt(150, R)
    v_tl = hex_pt(210, R)

    def shift_face(pts: list[tuple[float, float]], angle_deg: float, dist: float) -> list[tuple[float, float]]:
        a = math.radians(angle_deg)
        dx = math.cos(a) * dist
        dy = math.sin(a) * dist
        return [(x + dx, y + dy) for (x, y) in pts]

    c_pt = (cx, cy)
    top_face = shift_face([v_top, v_tr, c_pt, v_tl], -90, gap)
    left_face = shift_face([v_tl, c_pt, v_bot, v_bl], 150, gap)
    right_face = shift_face([c_pt, v_tr, v_br, v_bot], 30, gap)

    # Per-face soft drop shadow directly beneath each shifted face for clean 3D depth
    shadow = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow, "RGBA")
    off_y = s * 0.026
    for face in (top_face, left_face, right_face):
        sd.polygon([(x, y + off_y) for (x, y) in face], fill=(6, 62, 66, 90))
    canvas = Image.alpha_composite(canvas, shadow)
    draw = ImageDraw.Draw(canvas, "RGBA")

    # High-contrast luminous cube faces: pure white top, soft ice-mint left, crisp sky-white right
    draw.polygon(top_face, fill=(255, 255, 255, 255))
    draw.polygon(left_face, fill=(216, 252, 238, 255))
    draw.polygon(right_face, fill=(192, 238, 255, 255))

    # Crisp center routing hub dot
    if not compact:
        dot_r = s * 0.048
        draw.ellipse([cx - dot_r, cy - dot_r, cx + dot_r, cy + dot_r], fill=(255, 255, 255, 255))
        inner_r = s * 0.025
        draw.ellipse([cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r], fill=(10, 148, 224, 255))

    return canvas.resize((target_size, target_size), Image.Resampling.LANCZOS)


def encode_dib_bmp(img: Image.Image) -> bytes:
    """Encode RGBA image as 32-bit ICO BITMAPINFOHEADER + BGRA pixels + AND mask."""
    w, h = img.size
    rgba = img.convert("RGBA")
    px = rgba.load()

    # BITMAPINFOHEADER (40 bytes), biHeight is doubled (XOR + AND masks)
    header = struct.pack(
        "<IIIHHIIIIII",
        40,
        w,
        h * 2,
        1,      # planes
        32,     # bit count
        0,      # BI_RGB
        0,      # image size
        0,
        0,
        0,
        0,
    )
    # Bottom-up BGRA pixels
    xor_rows = bytearray()
    for y in range(h - 1, -1, -1):
        for x in range(w):
            r, g, b, a = px[x, y]
            xor_rows.extend((b, g, r, a))

    # 1-bit AND mask (row padded to 4 bytes)
    and_stride = ((w + 31) // 32) * 4
    and_rows = bytearray()
    for y in range(h - 1, -1, -1):
        row = bytearray(and_stride)
        for x in range(w):
            if px[x, y][3] < 16:
                row[x // 8] |= 0x80 >> (x % 8)
        and_rows.extend(row)

    return header + bytes(xor_rows) + bytes(and_rows)


def encode_png(img: Image.Image) -> bytes:
    buf = BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def write_ico(images: list[Image.Image], path: Path) -> None:
    entries = []
    blobs = []
    for im in images:
        w, h = im.size
        # Use standard 32-bit DIB for <=128 (universal tray/Explorer compatibility), PNG for 256
        data = encode_png(im) if w >= 256 else encode_dib_bmp(im)
        entries.append((w, h, data))
        blobs.append(data)

    offset = 6 + 16 * len(entries)
    out = bytearray(struct.pack("<HHH", 0, 1, len(entries)))
    for w, h, data in entries:
        bw = 0 if w >= 256 else w
        bh = 0 if h >= 256 else h
        out.extend(struct.pack("<BBBBHHII", bw, bh, 0, 0, 1, 32, len(data), offset))
        offset += len(data)
    for data in blobs:
        out.extend(data)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))


def main() -> None:
    rendered = [render_icon(sz, compact=(sz <= 24)) for sz in SIZES]
    write_ico(rendered, ICO_PATH)

    PREVIEW_PATH.parent.mkdir(parents=True, exist_ok=True)
    rendered[-1].save(PREVIEW_PATH, format="PNG", optimize=True)

    print(f"Generated {ICO_PATH} ({ICO_PATH.stat().st_size} bytes, sizes={SIZES})")
    print(f"Generated {PREVIEW_PATH} ({PREVIEW_PATH.stat().st_size} bytes, 256x256)")


if __name__ == "__main__":
    main()
