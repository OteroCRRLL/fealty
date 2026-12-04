"""Generate the app icons from the logo: src/mytube/web/static/mytube.ico (desktop shortcut)
and favicon.png (browser tab).

The emblem (static/logo.svg) is drawn on a black rounded square by Microsoft Edge in headless
mode (it ships with Windows), at 256 px, then scaled down here for the small sizes.
Standard library only. Usage: uv run python scripts/make_icon.py
"""

from __future__ import annotations

import struct
import subprocess
import tempfile
import zlib
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "src" / "mytube" / "web" / "static"
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
RENDER_SIZE = 256
ICO_SIZES = (16, 24, 32, 48, 256)
FAVICON_SIZE = 64

PAGE = """<!DOCTYPE html><html><head><style>
html, body {{ margin: 0; background: transparent; }}
.tile {{ width: {s}px; height: {s}px; border-radius: {r}px; background: #0a0a0a;
         display: flex; align-items: center; justify-content: center; }}
.tile img {{ width: {m}px; height: {m}px; }}
</style></head><body><div class="tile"><img src="{svg}"></div></body></html>"""


def render(size: int) -> bytes:
    """PNG screenshot of the icon tile, with a transparent background outside it."""
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "icon.html"
        shot = Path(tmp) / "icon.png"
        svg = (STATIC / "logo.svg").as_uri()
        page.write_text(PAGE.format(s=size, r=round(size * 0.22), m=round(size * 0.86), svg=svg))
        subprocess.run(
            [
                str(EDGE),
                "--headless=new",
                "--disable-gpu",
                "--hide-scrollbars",
                "--no-first-run",
                f"--user-data-dir={Path(tmp) / 'profile'}",
                "--default-background-color=00000000",
                f"--window-size={size},{size}",
                f"--screenshot={shot}",
                page.as_uri(),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        return shot.read_bytes()


def decode_png(data: bytes) -> tuple[int, int, list[bytearray]]:
    """RGBA rows of an 8-bit RGB/RGBA PNG."""
    pos, idat = 8, b""
    width = height = ctype = 0
    while pos < len(data):
        length, kind = struct.unpack(">I4s", data[pos : pos + 8])
        body = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, height, _depth, ctype = struct.unpack(">IIBB", body[:10])
        elif kind == b"IDAT":
            idat += body
    bpp = {2: 3, 6: 4}[ctype]
    raw, stride = zlib.decompress(idat), width * bpp
    rows, prev, i = [], bytearray(stride), 0
    for _ in range(height):
        kind, line = raw[i], bytearray(raw[i + 1 : i + 1 + stride])
        i += 1 + stride
        for x in range(stride):
            a = line[x - bpp] if x >= bpp else 0
            b, c = prev[x], (prev[x - bpp] if x >= bpp else 0)
            if kind == 1:
                line[x] = (line[x] + a) & 255
            elif kind == 2:
                line[x] = (line[x] + b) & 255
            elif kind == 3:
                line[x] = (line[x] + (a + b) // 2) & 255
            elif kind == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        prev = line
        rows.append(line if bpp == 4 else bytearray(_add_alpha(line)))
    return width, height, rows


def _add_alpha(line: bytearray) -> bytes:
    return b"".join(bytes(line[i : i + 3]) + b"\xff" for i in range(0, len(line), 3))


def downscale(rows: list[bytearray], size: int, target: int) -> list[bytearray]:
    """Area average (alpha-weighted) from size x size to target x target."""
    out = []
    for ty in range(target):
        y0, y1 = ty * size // target, (ty + 1) * size // target
        line = bytearray()
        for tx in range(target):
            x0, x1 = tx * size // target, (tx + 1) * size // target
            r = g = b = a = 0
            n = (y1 - y0) * (x1 - x0)
            for y in range(y0, y1):
                row = rows[y]
                for x in range(x0, x1):
                    pr, pg, pb, pa = row[4 * x : 4 * x + 4]
                    r, g, b, a = r + pr * pa, g + pg * pa, b + pb * pa, a + pa
            line.extend(
                [round(r / a), round(g / a), round(b / a), round(a / n)] if a else [0, 0, 0, 0]
            )
        out.append(line)
    return out


def encode_png(rows: list[bytearray]) -> bytes:
    size = len(rows)
    raw = b"".join(b"\x00" + bytes(row) for row in rows)

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def ico(images: dict[int, bytes]) -> bytes:
    out = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    for size, data in images.items():
        dim = 0 if size >= 256 else size
        out += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    return out + b"".join(images.values())


if __name__ == "__main__":
    width, height, rows = decode_png(render(RENDER_SIZE))
    assert (width, height) == (RENDER_SIZE, RENDER_SIZE), (width, height)
    images = {
        s: encode_png(rows if s == RENDER_SIZE else downscale(rows, RENDER_SIZE, s))
        for s in ICO_SIZES
    }
    (STATIC / "mytube.ico").write_bytes(ico(images))
    (STATIC / "favicon.png").write_bytes(encode_png(downscale(rows, RENDER_SIZE, FAVICON_SIZE)))
    print("written:", STATIC / "mytube.ico", STATIC / "favicon.png")
