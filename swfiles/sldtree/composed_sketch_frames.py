# SPDX-License-Identifier: LGPL-2.1-or-later
"""A placed sketch whose region stores a second, in-plane transform takes the two composed.

Inside a sketch's ResolvedFeatures region SOLIDWORKS can write two 104-byte transforms
(sketch_half_turn._frames): the sketch plane's frame, which the reader already uses, and a second one that
only turns and moves the sketch inside its own plane (its z axis is +-z and it has no z translation).
con-rod Sketch3 sits on the far face of the bar (frame A: diag(-1, 1, -1), z 11.43). Its region also holds
B: diag(-1, 1, -1) with the translation (-185.27, -0.229, 0). With A alone the Cut-Extrude2 hole lands at
x 15.6. With A composed with B (A(B s)) it lands at x 169.67, y 6.35, the mirror of Sketch2's hole at
x 8.128 on the 177.8 bar, where the stored solid has it. FW_COMPOSED_SKETCH_FRAME=0 turns it off.

A second record kind shifts a sketch inside its plane: a 0x01 byte, 16 zero bytes, a translation (three
doubles, metres) and the scale 1.0 (reader050-ai-r2: hook Sketch5 has this tail without the (0, 0, 1, 0 ...)
rotation in front of it; it moves by (-65.558, -0.2007), onto the arm at x -114.3..-12.7). Across the corpus its z always equals minus the sketch plane's
offset, and x, y are zero, except in long bolt_plunger Sketch7 (-0.7418, -1.4072) and hook Sketch3
(40.826, -4.304) (and con-rod Sketch3, which the composed frame above already places). long bolt_plunger's slot
reads x -0.742..2.758, y around -1.407; the stored slot (and short bolt_plunger's twin Sketch8) runs x 0..3.5,
y +-0.25: the sketch's points are stored relative to that shifted origin. A sketch with exactly one such
record, whose z agrees with its plane and whose x or y is not zero, moves its origin by -x, -y along its
own axes ("stored_sketch_shift"). FW_STORED_SKETCH_SHIFT=0 turns it off.
"""

from __future__ import annotations

import os
import struct

from .frames import _feature_names
from .sketch_half_turn import _frames, _key
from .stored_sketch_frames import _origin_half_turn

_TOL = 1e-6


def enabled() -> bool:
    return os.environ.get("FW_COMPOSED_SKETCH_FRAME", "1") != "0"


def _same(a: dict, b: dict) -> bool:
    return (all(abs(x - y) < _TOL for x, y in zip(a["rotation"], b["rotation"]))
            and all(abs(x - y) < 1e-4 for x, y in zip(a["origin"], b["origin"])))


def _in_plane(model: dict) -> bool:
    r, o = model["rotation"], model["origin"]
    return (abs(abs(r[8]) - 1.0) < _TOL and abs(r[2]) < _TOL and abs(r[5]) < _TOL and abs(r[6]) < _TOL
            and abs(r[7]) < _TOL and abs(o[2]) < 1e-6 and (abs(o[0]) > 1e-6 or abs(o[1]) > 1e-6))


def _compose(a: dict, b: dict) -> dict:
    ra, rb = a["rotation"], b["rotation"]
    rot = [sum(ra[3 * i + k] * rb[3 * k + j] for k in range(3)) for i in range(3) for j in range(3)]
    ob = b["origin"]
    origin = [sum(ra[3 * i + k] * ob[k] for k in range(3)) + a["origin"][i] for i in range(3)]
    return dict(a, rotation=[v + 0.0 for v in rot], origin=[v + 0.0 for v in origin])


def annotate(tree: dict, payload: bytes, names) -> list[str]:
    if not payload:
        return []
    by_offset, _by_object = _feature_names(payload, names)
    offsets = sorted(by_offset)
    regions = {}
    for index, start in enumerate(offsets):
        end = offsets[index + 1] if index + 1 < len(offsets) else len(payload)
        for name in by_offset[start]:
            regions.setdefault(name.value, []).append((start, end))
    composed = []
    for item in tree.get("features") or ():
        name = str(item.get("name") or "")
        sketch = item.get("sketch")
        if (item.get("type") != "ProfileFeature" or not isinstance(sketch, dict) or name.startswith("3DSketch")
                or not sketch.get("to_model") or not sketch.get("segments")):
            continue
        frame = sketch["to_model"]
        if not frame.get("rotation") or len(frame["rotation"]) != 9 or not frame.get("origin"):
            continue
        spans = regions.get(name) or []
        if len(spans) != 1:
            continue
        found = [m for m in _frames(payload, *spans[0]) if not _origin_half_turn(m)]
        distinct = {}
        for m in found:
            distinct.setdefault(_key(m), m)
        if len(distinct) != 2:
            continue
        first, second = distinct.values()
        if _same(first, frame) and _in_plane(second):
            a, b = first, second
        elif _same(second, frame) and _in_plane(first):
            a, b = second, first
        else:
            continue
        sketch["to_model"] = _compose(a, b)
        sketch["stored_transform_composed"] = True
        composed.append(name)
    return composed


_ONE = struct.pack("<d", 1.0)


def _shifts(payload: bytes, start: int, end: int) -> list[tuple[float, float, float]]:
    """Translations stored as: a 0x01 byte, 16 zero bytes, three doubles (metres), then the scale 1.0.

    The 72 bytes before the translation are a rotation (0, 0, 1, 0 ...) in long bolt_plunger Sketch7 and hook
    Sketch3, and other data in hook Sketch5, so only this tail is matched.
    """
    out = []
    cursor = start
    while True:
        at = payload.find(_ONE, cursor, end)
        if at < 0:
            break
        cursor = at + 1
        offset = at - 24
        if offset - 17 < start or payload[offset - 17] != 1 or any(payload[offset - 16:offset]):
            continue
        out.append(tuple(1000.0 * v for v in struct.unpack_from("<3d", payload, offset)))
    return out


def annotate_shift(tree: dict, payload: bytes, names) -> list[str]:
    if not payload or os.environ.get("FW_STORED_SKETCH_SHIFT", "1") == "0":
        return []
    by_offset, _by_object = _feature_names(payload, names)
    offsets = sorted(by_offset)
    regions = {}
    for index, start in enumerate(offsets):
        end = offsets[index + 1] if index + 1 < len(offsets) else len(payload)
        for name in by_offset[start]:
            regions.setdefault(name.value, []).append((start, end))
    shifted = []
    for item in tree.get("features") or ():
        name = str(item.get("name") or "")
        sketch = item.get("sketch")
        if (item.get("type") != "ProfileFeature" or not isinstance(sketch, dict) or name.startswith("3DSketch")
                or not sketch.get("to_model") or not sketch.get("segments")
                or sketch.get("stored_transform_composed") or sketch.get("stored_transform_frame")):
            continue
        frame = sketch["to_model"]
        rotation, origin = frame.get("rotation"), frame.get("origin")
        if not rotation or len(rotation) != 9 or not origin:
            continue
        spans = regions.get(name) or []
        if len(spans) != 1:
            continue
        found = {tuple(round(v, 6) for v in shift) for shift in _shifts(payload, *spans[0])}
        moving = [shift for shift in found if abs(shift[0]) > 1e-4 or abs(shift[1]) > 1e-4]
        if len(found) != 1 or len(moving) != 1:
            continue
        dx, dy, dz = moving[0]
        if any(abs(abs(value) - 1000.0) < 1e-6 for value in (dx, dy, dz)):
            # reader050-al: a component of exactly 1 m is a unit axis vector, not a translation
            # (servo_micro_longrunner_sg90 Sketch1 tail (0, 1, 0) moved the whole part 1000 mm; 174.6 %)
            continue
        normal = rotation[6:9]
        if abs(dz + sum(o * n for o, n in zip(origin, normal))) > 1e-4:
            continue
        u, v = rotation[0:3], rotation[3:6]
        sketch["to_model"] = dict(frame, origin=[origin[i] - dx * u[i] - dy * v[i] + 0.0 for i in range(3)])
        sketch["stored_sketch_shift"] = [-dx + 0.0, -dy + 0.0]
        shifted.append(name)
    return shifted


__all__ = ["annotate", "annotate_shift", "enabled"]
