# SPDX-License-Identifier: LGPL-2.1-or-later
"""Where a reference plane lies, from the plane's own record.

The region of a reference plane in ResolvedFeatures starts with the plane itself, whatever it was made from (offset, mid
plane, through points, parallel at a point): a point and the normal, a byte 1, and a rotation by rows whose columns are the
plane's x, y and the same normal, and the translation from model to sketch axes. Records of the planes and faces it was
made from come after it.

A sketch on the plane holds the same rotation and translation alone, without a point, so it can be read the wrong way
round. That happened when the plane itself wasn't read: part2_sldprt Sketch5 and Sketch6 on a mid plane came out turned by
180 degrees on the far side of the origin. A sketch whose frame is the inverse of its plane's frame, and does not lie on the plane,
takes the plane's frame. A plane that was left at the origin is put where its record says.
"""

from __future__ import annotations

import os
from struct import unpack_from

from .stored_sketch_frames import _inverse, _near, _regions, _support

_IDENTITY = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]


def enabled() -> bool:
    return os.environ.get("FW_STORED_PLANES", "1") != "0"


def own_frame(payload: bytes, start: int, end: int):
    """The frame of the plane whose region this is: its first record, or None."""
    flag = payload.find(b"\x01", start + 48, end - 104)
    while flag >= 0:
        values, turn, move = unpack_from("<6d", payload, flag - 48), unpack_from("<9d", payload, flag + 1), unpack_from("<4d", payload, flag + 73)
        axes = [turn[k::3] for k in range(3)]
        if (all(abs(v) <= 1.0 + 1e-9 for v in values[3:] + turn) and all(abs(v) < 1e3 for v in values[:3] + move[:3])   # no NaN
                and move[3] == 1.0
                and all(abs(sum(a * b for a, b in zip(axes[i], axes[k])) - (i == k)) < 1e-9 for i in range(3) for k in range(i, 3))
                and all(abs(a - b) < 1e-9 for a, b in zip(axes[2], values[3:]))
                and all(abs(sum(a * b for a, b in zip(axis, values[:3])) + m) < 1e-9 for axis, m in zip(axes, move))):
            return {"rotation": [v + 0.0 for axis in axes for v in axis], "origin": [1000.0 * v + 0.0 for v in values[:3]], "scale": 1.0}
        flag = payload.find(b"\x01", flag + 1, end - 104)
    return None


def annotate(tree: dict, payload: bytes, names) -> list[str]:
    """Put planes and sketches where the planes' records say; returns the names that moved."""
    planes = [item for item in tree.get("features") or () if item.get("kind") == "plane"]
    if not payload or not planes:
        return []
    regions, frames, moved = _regions(payload, names), {}, []
    for item in planes:
        spans = regions.get(item["name"]) or []
        frame = own_frame(payload, *spans[0]) if len(spans) == 1 else None
        if frame is None:
            continue
        frames[item["name"]] = frame
        if (list(item.get("rotation") or ()) == _IDENTITY and list(item.get("origin") or ()) == [0.0, 0.0, 0.0]
                and not _near(item, frame) and not any(key.startswith("native_") for key in item)):
            item["rotation"], item["origin"] = frame["rotation"], frame["origin"]
            moved.append(item["name"])
    for item in tree["features"]:
        sketch = item.get("sketch")
        had = sketch.get("to_model") if isinstance(sketch, dict) else None
        on = [frames[parent] for parent in item.get("parents") or () if parent in frames]
        if (had and len(on) == 1 and not sketch.get("face_frame") and _support(had) != _support(on[0]) and _near(_inverse(had), on[0])):
            sketch["to_model"] = dict(on[0])
            moved.append(item["name"])
    return moved
