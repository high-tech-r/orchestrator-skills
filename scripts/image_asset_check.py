"""Bounded mechanical PNG gate for static game images (8-bit RGB/RGBA)."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys
import zlib

MAX_BYTES = 64 * 1024 * 1024
MAX_PIXELS = 4096 * 4096
SIGNATURE = b"\x89PNG\r\n\x1a\n"


def paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p-a), abs(p-b), abs(p-c)
    return a if pa <= pb and pa <= pc else b if pb <= pc else c


def validate_spec(width, height, alpha):
    if (type(width) is not int or type(height) is not int or not 1 <= width <= 4096
            or not 1 <= height <= 4096 or width * height > MAX_PIXELS
            or alpha not in ("required", "opaque", "either")):
        raise ValueError("Invalid PNG specification.")


def check(path: Path, *, width: int, height: int, alpha: str):
    validate_spec(width, height, alpha)
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected a regular PNG file.")
    with path.open("rb") as f:
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES or not data.startswith(SIGNATURE):
        raise ValueError("Invalid or oversized PNG.")
    offset, header, end, seen_idat, closed_idat = 8, None, False, False, False
    idat = bytearray()
    chunks = 0
    while offset < len(data):
        chunks += 1
        if chunks > 10000 or offset + 12 > len(data):
            raise ValueError("Invalid PNG chunk count or structure.")
        length = struct.unpack_from(">I", data, offset)[0]
        name = data[offset+4:offset+8]
        finish = offset + 12 + length
        if finish > len(data):
            raise ValueError("Truncated PNG chunk.")
        payload = data[offset+8:finish-4]
        crc = struct.unpack_from(">I", data, finish-4)[0]
        if zlib.crc32(name + payload) & 0xffffffff != crc:
            raise ValueError("PNG CRC mismatch.")
        if header is None:
            if name != b"IHDR" or length != 13:
                raise ValueError("Missing PNG header.")
            header = struct.unpack(">IIBBBBB", payload)
            w, h, depth, color, compression, filt, interlace = header
            validate_spec(w, h, alpha)
            if depth != 8 or color not in (2, 6) or compression or filt or interlace:
                raise ValueError("Only non-interlaced 8-bit RGB/RGBA PNG is supported.")
        elif name == b"IHDR":
            raise ValueError("Duplicate PNG header.")
        elif name == b"IDAT":
            if closed_idat:
                raise ValueError("Nonconsecutive IDAT chunks.")
            seen_idat = True
            idat.extend(payload)
        elif name == b"IEND":
            if length or not seen_idat or finish != len(data):
                raise ValueError("Invalid PNG end.")
            end = True
            break
        else:
            if seen_idat:
                closed_idat = True
            # No APNG, color-key transparency or unknown critical chunks.
            if name in (b"acTL", b"fcTL", b"fdAT", b"tRNS") or not (name[0] & 32):
                raise ValueError("Unsupported PNG chunk.")
            if len(name) != 4 or any(not (65 <= v <= 90 or 97 <= v <= 122) for v in name):
                raise ValueError("Invalid PNG chunk name.")
        offset = finish
    if not end or header is None:
        raise ValueError("Incomplete PNG.")
    w, h, _, color, _, _, _ = header
    bpp = 4 if color == 6 else 3
    stride = w * bpp + 1
    expected = stride * h
    dec = zlib.decompressobj()
    raw = dec.decompress(idat, expected + 1)
    if len(raw) != expected or not dec.eof or dec.unconsumed_tail or dec.unused_data:
        raise ValueError("Invalid or oversized decoded PNG pixels.")
    transparent, visible = False, color == 2
    previous = bytearray(w)
    for row in range(h):
        start = row * stride
        method = raw[start]
        if method > 4:
            raise ValueError("Invalid PNG filter.")
        if color != 6:
            continue
        # Decode just the alpha channel; PNG filters predict same-channel bytes.
        current = bytearray(w)
        for x in range(w):
            left = current[x-1] if x else 0
            up = previous[x]
            corner = previous[x-1] if x else 0
            pred = (0 if method == 0 else left if method == 1 else up if method == 2
                    else (left + up)//2 if method == 3 else paeth(left, up, corner))
            a = (raw[start + 4 + x*4] + pred) & 255
            current[x] = a
            transparent |= a < 255
            visible |= a > 0
        previous = current
    failures = []
    if (w, h) != (width, height):
        failures.append("dimensions_mismatch")
    if not visible:
        failures.append("fully_transparent")
    if alpha == "required" and not transparent:
        failures.append("transparency_missing")
    if alpha == "opaque" and transparent:
        failures.append("unexpected_transparency")
    return {"status": "failed" if failures else "checked", "sha256": hashlib.sha256(data).hexdigest(),
            "metrics": {"width": w, "height": h, "channels": bpp, "has_transparency": transparent,
                        "has_visible_pixels": visible}, "failures": failures, "visual_review_required": True}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input", required=True, type=Path)
    p.add_argument("--width", required=True, type=int)
    p.add_argument("--height", required=True, type=int)
    p.add_argument("--alpha", required=True, choices=("required", "opaque", "either"))
    a = p.parse_args()
    try:
        result = check(a.input, width=a.width, height=a.height, alpha=a.alpha)
    except (OSError, ValueError, zlib.error):
        result = {"status": "failed", "sha256": None, "failures": ["invalid_or_unsupported_png"],
                  "visual_review_required": True}
    print(json.dumps(result))
    return 0 if result["status"] == "checked" else 1


if __name__ == "__main__":
    sys.exit(main())
