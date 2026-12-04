"""Generate src/mytube/web/static/mytube.ico (desktop shortcut icon) and favicon.png.

A teal rounded square with a white "play" triangle. Standard library only (PNG inside ICO).
Usage: uv run python scripts/make_icon.py
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "src" / "mytube" / "web" / "static"
BACKGROUND = (31, 111, 120)  # teal: our own, not YouTube's red
WHITE = (255, 255, 255)


def pixel(x: float, y: float, size: int) -> tuple[int, int, int, int]:
    """Colour at (x, y) in a size x size image: rounded square + play triangle."""
    u, v = x / size, y / size
    r = 0.22  # corner radius
    cx, cy = min(max(u, r), 1 - r), min(max(v, r), 1 - r)
    if (u - cx) ** 2 + (v - cy) ** 2 > r * r:
        return (0, 0, 0, 0)
    # Triangle pointing right: left edge at 0.38, tip at 0.72, height 0.30..0.70.
    if 0.38 <= u <= 0.72:
        half = 0.20 * (0.72 - u) / 0.34
        if abs(v - 0.5) <= half:
            return (*WHITE, 255)
    return (*BACKGROUND, 255)


def png(size: int, samples: int = 4) -> bytes:
    rows = bytearray()
    for y in range(size):
        rows.append(0)  # filter: none
        for x in range(size):
            acc = [0, 0, 0, 0]
            for sy in range(samples):  # supersampling for smooth edges
                for sx in range(samples):
                    p = pixel(x + (sx + 0.5) / samples, y + (sy + 0.5) / samples, size)
                    for i in range(4):
                        acc[i] += p[i]
            rows.extend(round(c / samples**2) for c in acc)

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
        + chunk(b"IEND", b"")
    )


def ico(sizes: list[int]) -> bytes:
    images = [png(s) for s in sizes]
    out = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    for size, data in zip(sizes, images, strict=True):
        dim = 0 if size >= 256 else size
        out += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    return out + b"".join(images)


if __name__ == "__main__":
    STATIC.mkdir(parents=True, exist_ok=True)
    (STATIC / "mytube.ico").write_bytes(ico([16, 32, 48, 256]))
    (STATIC / "favicon.png").write_bytes(png(64))
    print("written:", STATIC / "mytube.ico", STATIC / "favicon.png")
