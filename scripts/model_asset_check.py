"""Mechanical gate for self-contained binary glTF 2.0 (GLB) models. Standard library only.

Checks structure, size, triangle count and embedded textures. It does not judge
shape, topology, scale, rigging, look or rights.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import math
from pathlib import Path
import struct
import sys

MAX_BYTES = 128 * 1024 * 1024
MAX_TRIANGLES = 2_000_000


def validate_spec(max_triangles, max_bytes, textures):
    if (type(max_triangles) is not int or not 1 <= max_triangles <= MAX_TRIANGLES
            or type(max_bytes) is not int or not 1 <= max_bytes <= MAX_BYTES
            or textures not in ("required", "either")):
        raise ValueError("Invalid GLB specification.")


def part(doc, name):
    value = doc.get(name, [])
    if not isinstance(value, list) or any(not isinstance(x, dict) for x in value):
        raise ValueError("Invalid glTF list.")
    return value


def at(items, index):
    if type(index) is not int or not 0 <= index < len(items):
        raise ValueError("Invalid glTF index.")
    return items[index]


def size(value):
    if type(value) is not int or value < 0:
        raise ValueError("Invalid glTF number.")
    return value


def chunks(data):
    if len(data) < 20 or struct.unpack_from("<4sII", data) != (b"glTF", 2, len(data)):
        raise ValueError("Not a complete GLB 2.0 file.")
    found, offset = [], 12
    while offset < len(data):
        if offset + 8 > len(data):
            raise ValueError("Truncated GLB chunk.")
        length, kind = struct.unpack_from("<I4s", data, offset)
        body = data[offset + 8:offset + 8 + length]
        if len(body) != length or length % 4:
            raise ValueError("Truncated GLB chunk.")
        found.append((kind, body))
        offset += 8 + length
    if len(found) < 2 or found[0][0] != b"JSON" or found[1][0] != b"BIN\0":
        raise ValueError("GLB needs JSON and BIN chunks.")
    return found[0][1], found[1][1]


def check(path: Path, *, max_triangles: int, max_bytes: int, textures: str):
    validate_spec(max_triangles, max_bytes, textures)
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected a regular GLB file.")
    with path.open("rb") as f:
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Oversized GLB.")
    raw, binary = chunks(data)
    try:
        doc = json.loads(raw)
    except RecursionError:
        raise ValueError("Invalid glTF JSON.") from None
    if not isinstance(doc, dict):
        raise ValueError("Invalid glTF JSON.")
    buffers, views, accessors, images = (part(doc, n) for n in ("buffers", "bufferViews", "accessors", "images"))
    # Self-contained: nothing may be fetched from a path or a URL later.
    if len(buffers) != 1 or "uri" in buffers[0] or any("uri" in i for i in images):
        raise ValueError("GLB refers to data outside the file.")
    if not 0 < size(buffers[0].get("byteLength")) <= len(binary):
        raise ValueError("Invalid GLB buffer.")
    for view in views:
        if view.get("buffer") != 0 or size(view.get("byteOffset", 0)) + size(view.get("byteLength")) > buffers[0]["byteLength"]:
            raise ValueError("glTF view outside the buffer.")
    for picture in images:
        at(views, picture.get("bufferView"))
    triangles, extent = 0, 0.0
    for mesh in part(doc, "meshes"):
        for primitive in part(mesh, "primitives"):
            mode = primitive.get("mode", 4)
            if mode not in (4, 5, 6):
                continue
            attributes = primitive.get("attributes")
            if not isinstance(attributes, dict):
                raise ValueError("Invalid glTF primitive.")
            position = at(accessors, attributes.get("POSITION"))
            low, high = position.get("min"), position.get("max")
            if any(not isinstance(v, list) or len(v) != 3 or any(type(n) not in (int, float) or not math.isfinite(n) for n in v)
                   for v in (low, high)):
                raise ValueError("Invalid glTF bounds.")
            extent = max(extent, *(b - a for a, b in zip(low, high)))
            corners = size((at(accessors, primitive["indices"]) if "indices" in primitive else position).get("count"))
            triangles += corners // 3 if mode == 4 else max(0, corners - 2)
    textured = bool(images and part(doc, "textures") and part(doc, "materials"))
    failures = []
    if not triangles:
        failures.append("no_triangles")
    if triangles > max_triangles:
        failures.append("too_many_triangles")
    if extent <= 0:
        failures.append("empty_bounds")
    if len(data) > max_bytes:
        failures.append("file_too_large")
    if textures == "required" and not textured:
        failures.append("textures_missing")
    return {"status": "failed" if failures else "checked", "sha256": hashlib.sha256(data).hexdigest(),
            "metrics": {"bytes": len(data), "triangles": triangles, "images": len(images), "textured": textured,
                        "animations": len(part(doc, "animations"))},
            "failures": failures, "visual_review_required": True}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input", required=True, type=Path)
    p.add_argument("--max-triangles", required=True, type=int)
    p.add_argument("--max-bytes", required=True, type=int)
    p.add_argument("--textures", default="either", choices=("required", "either"))
    a = p.parse_args()
    try:
        result = check(a.input, max_triangles=a.max_triangles, max_bytes=a.max_bytes, textures=a.textures)
    except (OSError, ValueError, TypeError):
        result = {"status": "failed", "sha256": None, "failures": ["invalid_or_unsupported_glb"],
                  "visual_review_required": True}
    print(json.dumps(result))
    return 0 if result["status"] == "checked" else 1


if __name__ == "__main__":
    sys.exit(main())
