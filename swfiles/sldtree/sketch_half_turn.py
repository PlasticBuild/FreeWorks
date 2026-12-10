# SPDX-License-Identifier: LGPL-2.1-or-later
"""A placed sketch whose frame is turned half a turn about its normal takes the transform stored in its region.

Inside a sketch's ResolvedFeatures region, SOLIDWORKS writes a 104-byte orthonormal model-to-sketch transform
(9 doubles, a translation in metres, scale 1.0; frames._inverse_transform). Across the corpus, three placed
sketches have a reader frame with that transform's normal and plane, but x and y reversed: base_plunger
Sketch3, plunger Sketch3 and baseplate Sketch2. On base_plunger the profile then lands below the base, and
Boss-Extrude2 goes from 16.98 % to 38.17 % off; with the stored transform the part rebuilds to 0.968 %.
FW_STORED_SKETCH_TURN=0 turns it off.
"""

from __future__ import annotations

import struct

from .frames import _feature_names, _inverse_transform, _to_model

_IDENTITY = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
_ONE = struct.pack("<d", 1.0)


def _frames(payload: bytes, start: int, end: int) -> list[dict]:
    out = []
    cursor = start
    while True:
        at = payload.find(_ONE, cursor, end)
        if at < 0:
            break
        cursor = at + 1
        offset = at - 96
        if offset < start:
            continue
        frame = _inverse_transform(payload[offset:offset + 104])
        if frame is None:
            continue
        model = _to_model(frame)
        if [round(v, 12) for v in model["rotation"]] == _IDENTITY and all(abs(v) < 1e-9 for v in model["origin"]):
            continue
        out.append(model)
    return out


def _key(model: dict):
    return tuple(round(v + 0.0, 6) for v in model["rotation"]) + tuple(round(v + 0.0, 4) for v in model["origin"])


def annotate(tree: dict, payload: bytes, names) -> list[str]:
    """A placed sketch whose frame is the region's stored transform turned half a turn about the normal.

    base_plunger Sketch3 (and plunger Sketch3, baseplate Sketch2): the reader's frame has the stored
    transform's normal and plane, but x and y reversed, so the profile (y 6.35..31.66, standing on the
    base) lands below it, and Boss-Extrude2 goes from 16.98 % to 38.17 %. When every non-identity
    transform of the region is the same one, has the same z axis and plane, and its x and y axes are
    exactly the reverse of the frame's, the sketch takes the stored transform ("stored_transform_turn").
    """
    if not payload:
        return []
    by_offset, _by_object = _feature_names(payload, names)
    offsets = sorted(by_offset)
    regions = {}
    for index, start in enumerate(offsets):
        end = offsets[index + 1] if index + 1 < len(offsets) else len(payload)
        for name in by_offset[start]:
            regions.setdefault(name.value, []).append((start, end))
    turned = []
    for item in tree.get("features") or ():
        name = item.get("name") or ""
        sketch = item.get("sketch")
        if (item.get("type") != "ProfileFeature" or not isinstance(sketch, dict) or name.startswith("3DSketch")
                or sketch.get("stored_transform_frame")):
            continue
        frame = sketch.get("to_model") or {}
        rotation, origin = frame.get("rotation"), frame.get("origin")
        if not rotation or len(rotation) != 9 or not origin:
            continue
        spans = regions.get(name) or []
        if len(spans) != 1:
            continue
        found = _frames(payload, *spans[0])
        if not found or len({_key(model) for model in found}) != 1:
            continue
        stored = found[-1]
        rows = stored["rotation"]
        if not (all(abs(a - b) < 1e-6 for a, b in zip(rows[6:9], rotation[6:9]))
                and all(abs(a + b) < 1e-6 for a, b in zip(rows[0:6], rotation[0:6]))):
            continue
        normal = rotation[6:9]
        if abs(sum(a * b for a, b in zip(origin, normal)) - sum(a * b for a, b in zip(stored["origin"], normal))) > 1e-6:
            continue
        sketch["to_model"] = dict(frame, rotation=list(rows), origin=list(stored["origin"]))
        sketch["stored_transform_turn"] = True
        turned.append(name)
    return turned


__all__ = ["annotate"]
