# SPDX-License-Identifier: LGPL-2.1-or-later
"""Sketch planes of native SLDPRT files saved by SOLIDWORKS 2025.

1. Sketches on offset reference planes: 2025 stores the frame origin in the sketch's own axes
   (0, 0, offset) where earlier releases stored it in model space. Read as model space, such a
   sketch lands on the plane it was offset from (CrutchPart4 Sketch2 lay on Top Plane instead of
   50 mm above it, so its loft had no volume). The origin is converted when it is a pure local z
   offset and the model-space reading is not on the sketch normal: a sketch's origin is the model
   origin projected onto the sketch plane, so in model space it always lies on the normal.
2. Sketches on model faces: 2025 stores no frame for them. Their geometry is decoded from the
   sketch block that follows the sketch's name, and the sketch is marked "face_plane_search": the
   rebuilder places it on the planar face whose circular edges match the sketch's arcs.
"""

from __future__ import annotations

import math

from .config_sketches import located_blocks

FIRST_2025 = 18000
_EPS = 1e-6
UNRESOLVED = "sketch support plane is unresolved"


def _local_origin(to_model: dict) -> list[float] | None:
    rotation, origin = to_model.get("rotation"), to_model.get("origin")
    if not rotation or not origin or len(rotation) != 9:
        return None
    x, y, z = rotation[0:3], rotation[3:6], rotation[6:9]
    length = math.sqrt(sum(v * v for v in origin))
    if length < _EPS:
        return None
    along = sum(a * b for a, b in zip(origin, z))
    if abs(abs(along) - length) <= _EPS * max(1.0, length):
        return None                         # already on the normal: model space
    if abs(origin[0]) > _EPS or abs(origin[1]) > _EPS:
        return None                         # not a pure local offset: leave it alone
    return [origin[2] * z[i] for i in range(3)]


def fix_local_origins(tree: dict, version: int | None) -> list[str]:
    if version is None or version < FIRST_2025:
        return []
    fixed = []
    for item in tree.get("features", ()):
        sketch = item.get("sketch")
        if not isinstance(sketch, dict) or not isinstance(sketch.get("to_model"), dict):
            continue
        model = _local_origin(sketch["to_model"])
        if model is not None:
            sketch["to_model"] = dict(sketch["to_model"], origin=model)
            sketch["native_local_origin"] = True
            fixed.append(item["name"])
    return fixed


def _plane_frame(payload: bytes, start: int, end: int):
    """The first stored plane frame (``moFaceRefPlnData_c``, 97 bytes) in a plane's own records."""
    from .frames import _fixed_face_frame

    for at in range(start, max(start, end - 97)):
        frame = _fixed_face_frame(payload[at:at + 97])
        if frame is not None:
            return frame
    return None


def plane_sides(tree: dict, payload: bytes | None, names: list) -> list[str]:
    """Put a converted local origin on the side of the sketch's plane that the plane's frame gives.

    The local offset d is along the sketch normal n for most sketches, but for a sketch whose axes are
    turned half a turn about n (ValveBluePart1 Sketch23 on Plane6: u = -x, v = -z) it is along -n. The
    parent plane's own frame stores its model origin, so the origin is taken from there when that
    origin lies the same distance from the model origin along n, on the other side.
    """
    if not payload:
        return []
    offsets = sorted({name.offset for name in names})
    fixed = []
    for item in tree.get("features", ()):
        sketch = item.get("sketch")
        parents = item.get("parents") or ()
        if not isinstance(sketch, dict) or not sketch.get("native_local_origin") or len(parents) != 1:
            continue
        rows = [name for name in names if name.value == parents[0]]
        if len(rows) != 1:
            continue
        start = rows[0].offset
        end = next((offset for offset in offsets if offset > start), len(payload))
        frame = _plane_frame(payload, start, end)
        if frame is None:
            continue
        normal = sketch["to_model"]["rotation"][6:9]
        origin = sketch["to_model"]["origin"]
        along = sum(a * b for a, b in zip(frame.origin, normal))
        current = sum(a * b for a, b in zip(origin, normal))
        if abs(abs(along) - abs(current)) <= _EPS * max(1.0, abs(along)) and along * current < 0:
            sketch["to_model"] = dict(sketch["to_model"], origin=[along * n for n in normal])
            fixed.append(item["name"])
    return fixed


def face_sketches(tree: dict, payload: bytes | None, names: list, version: int | None) -> list[str]:
    if version is None or version < FIRST_2025 or not payload:
        return []
    plane_sides(tree, payload, names)       # runs here: this is the step that has the payload
    features = tree.get("features", [])
    wanted = {item["name"]: item for item in features
              if item.get("type") == "ProfileFeature"
              and ("sketch" not in item or (item["sketch"].get("face_plane_search") and not item["sketch"].get("to_model")))
              and any(row.get("where") == item["name"] and row.get("error") == UNRESOLVED
                      for row in tree.get("errors", ()))}
    if not wanted:
        return []
    feature_names = {item.get("name") for item in features}
    owners = sorted((record.offset, record.value) for record in names if record.value in feature_names)
    blocks = located_blocks(payload)
    filled = []
    for position, (offset, value) in enumerate(owners):
        item = wanted.get(value)
        if item is None:
            continue
        end = owners[position + 1][0] if position + 1 < len(owners) else len(payload)
        inside = [block for start, block in blocks if offset < start < end]
        if len(inside) != 1 or inside[0] is None:
            continue
        if not any(segment["kind"] == "arc" for segment in inside[0]["segments"]):
            continue                        # the plane is found through the sketch's arcs
        item["sketch"] = {"segments": inside[0]["segments"], "points": inside[0]["points"],
                          "relations": [], "dimensions": item.get("dimensions", []),
                          "face_plane_search": True}
        filled.append(value)
    if filled:
        tree["errors"] = [row for row in tree.get("errors", ())
                          if not (row.get("where") in filled and row.get("error") == UNRESOLVED)]
    return filled


__all__ = ["face_sketches", "fix_local_origins", "plane_sides"]
