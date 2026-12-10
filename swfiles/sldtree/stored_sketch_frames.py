# SPDX-License-Identifier: LGPL-2.1-or-later
"""A sketch whose support plane is unresolved takes the frame stored in its own region.

Inside a sketch's ResolvedFeatures region, SOLIDWORKS writes 104-byte orthonormal model-to-sketch transforms
(sketch_half_turn._frames). For a sketch that normalize left without a frame ("sketch support plane is
unresolved", geometry kept for the face search), the frames of its region are read; a plain half-turn about z
at the origin (rotation diag(-1, -1, 1), no translation) is left out, since it appears in regions of sketches on
every kind of plane. When at least one frame is left and every one of them lies on the same plane (same normal,
same offset along it), the sketch takes the last one and is marked "stored_transform_frame". Across the corpus,
for sketches the reader already places, this choice gives the reader's frame in 217 of 253 sketches and the
reader's plane in 220. The face search is KEPT: the rebuilder places a face-search sketch on the first stored
face that fits it, so the stored frame only decides where no face fits (baseplate Sketch3 on the top face y = 5,
robotsupport Sketch4 on the Top plane). FW_STORED_SKETCH_FRAME=0 turns it off.
"""

from __future__ import annotations

import os

from .frames import _feature_names
from .sketch_half_turn import _frames

UNRESOLVED = "sketch support plane is unresolved"
_HALF_TURN_Z = (-1.0, 0.0, 0.0, 0.0, -1.0, 0.0, 0.0, 0.0, 1.0)


def enabled() -> bool:
    return os.environ.get("FW_STORED_SKETCH_FRAME", "1") != "0"


def _origin_half_turn(model: dict) -> bool:
    return (tuple(round(v + 0.0, 6) for v in model["rotation"]) == _HALF_TURN_Z
            and all(abs(v) < 1e-6 for v in model["origin"]))


def _plane(model: dict):
    normal = [round(v + 0.0, 6) for v in model["rotation"][6:9]]
    offset = sum(n * o for n, o in zip(model["rotation"][6:9], model["origin"]))
    return tuple(normal) + (round(offset + 0.0, 4),)


def annotate(tree: dict, payload: bytes, names) -> list[str]:
    if not payload:
        return []
    unresolved = {row.get("where") for row in tree.get("errors") or () if row.get("error") == UNRESOLVED}
    if not unresolved:
        return []
    by_offset, _by_object = _feature_names(payload, names)
    offsets = sorted(by_offset)
    regions = {}
    for index, start in enumerate(offsets):
        end = offsets[index + 1] if index + 1 < len(offsets) else len(payload)
        for name in by_offset[start]:
            regions.setdefault(name.value, []).append((start, end))
    placed = []
    for item in tree.get("features") or ():
        name = item.get("name")
        sketch = item.get("sketch")
        if (name not in unresolved or item.get("type") != "ProfileFeature" or not isinstance(sketch, dict)
                or sketch.get("to_model") or not sketch.get("segments") or str(name).startswith("3DSketch")):
            continue
        spans = regions.get(name) or []
        if len(spans) != 1:
            continue
        found = [model for model in _frames(payload, *spans[0]) if not _origin_half_turn(model)]
        if not found or len({_plane(model) for model in found}) != 1:
            continue
        sketch["to_model"] = found[-1]
        sketch["stored_transform_frame"] = True
        placed.append(name)
    if placed:
        tree["errors"] = [row for row in tree.get("errors") or ()
                          if not (row.get("where") in placed and row.get("error") == UNRESOLVED)]
    return placed
