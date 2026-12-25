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

A sketch that lies on a face of the model has a face record (see _face_record), and then its frame is certain ("face_frame"):
the axes of the face, moved on by a second transform when the region holds one. SOLIDWORKS writes that one either as the
finished frame, on the same plane, or as a turn, flip or move of the sketch in its own plane, so that the point s of the
sketch is at A(B(s)). In the 185 real parts, 330 sketches have the record; in 86 the choice matters, and there this frame
puts at least as many lines and arcs on edges of the stored body as any other. It also corrects frames that were read
another way (part3_sldprt Sketch2, model mania 2006 Sketch3).
"""

from __future__ import annotations

import os
from struct import unpack_from

from .end_face import _name, _name_at, all_names, of_class
from .frames import _feature_names
from .selections import _MARKER
from .sketch_half_turn import _frames

UNRESOLVED = "sketch support plane is unresolved"
_NAME_WITHIN = 320              # bytes behind a face record; the marker of the face's name is 160 to 243 behind it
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


def _face_record(payload: bytes, start: int, end: int):
    """(frame, height in mm, end of the record) of the face a sketch lies on, from its moFaceRefPlnData_c record: a point and
    the normal, a byte 1, and a rotation by rows whose columns are the face's x and y and the same normal. None without
    exactly one plane."""
    planes = {}
    flag = payload.find(b"\x01", start + 48, end - 72)
    while flag >= 0:
        values, turn = unpack_from("<6d", payload, flag - 48), unpack_from("<9d", payload, flag + 1)
        axes = [turn[k::3] for k in range(3)]
        if (all(abs(v) <= 1.0 + 1e-9 for v in values[3:] + turn) and all(abs(v) < 1e3 for v in values[:3])     # no NaN
                and all(abs(sum(a * b for a, b in zip(axes[i], axes[k])) - (i == k)) < 1e-9
                        for i in range(3) for k in range(i, 3))
                and all(abs(a - b) < 1e-9 for a, b in zip(axes[2], values[3:]))):
            frame = {"rotation": [v + 0.0 for axis in axes for v in axis], "origin": [1000.0 * v + 0.0 for v in values[:3]],
                     "scale": 1.0}
            planes[_plane(frame)] = frame, sum(a * b for a, b in zip(axes[2], frame["origin"])), flag + 73
        flag = payload.find(b"\x01", flag + 1, end - 72)
    return next(iter(planes.values())) if len(planes) == 1 else None


def _near(a: dict, b: dict) -> bool:
    return (all(abs(x - y) < 1e-6 for x, y in zip(a["rotation"], b["rotation"]))
            and all(abs(x - y) < 1e-4 for x, y in zip(a["origin"], b["origin"])))


def _inverse(model: dict) -> dict:
    axes, origin = [model["rotation"][3 * i:3 * i + 3] for i in range(3)], model["origin"]
    return dict(model, rotation=[axis[k] for k in range(3) for axis in axes],
                origin=[-sum(a * b for a, b in zip(axis, origin)) for axis in axes])


def _in_own_plane(model: dict) -> bool:
    """The transform leaves the sketch in its plane: its z axis is +-z, and it moves nothing along it."""
    return abs(abs(model["rotation"][8]) - 1.0) < 1e-6 and abs(model["origin"][2]) < 1e-6


def compose(a: dict, b: dict) -> dict:
    """The frame of a sketch whose points go through b first and then through a. The rows of a rotation are the axes."""
    ra, rb = a["rotation"], b["rotation"]
    return dict(a, rotation=[sum(rb[3 * i + k] * ra[3 * k + j] for k in range(3)) + 0.0 for i in range(3) for j in range(3)],
                origin=[a["origin"][j] + sum(b["origin"][k] * ra[3 * k + j] for k in range(3)) + 0.0 for j in range(3)])


def _face_frame(payload: bytes, start: int, end: int):
    """The frame of a sketch on a face, or None without a face record or with a transform that isn't understood."""
    record = _face_record(payload, start, end)
    if record is None:
        return None
    face = record[0]
    back = _inverse(face)
    others = [model for model in _frames(payload, start, end) if not _near(model, face) and not _near(model, back)]
    own = [compose(face, model) for model in others if _in_own_plane(model)]
    finished = [model for model in others if _plane(model) == _plane(face)]
    if any(model not in finished and not _in_own_plane(model) for model in others):
        return None                 # arm left Sketch4, link_plunger Sketch2: turned with their assembly
    if any(_near(model, frame) for model in finished for frame in own):
        return own[-1]
    finished = [model for model in finished if not _in_own_plane(model)] or finished * (not own)
    return (finished or own or [face])[-1]


def _regions(payload: bytes, names) -> dict[str, list]:
    """The part of the payload that belongs to each feature name: from the name to the next one."""
    by_offset, _by_object = _feature_names(payload, names)
    offsets = sorted(by_offset)
    regions = {}
    for start, end in zip(offsets, offsets[1:] + [len(payload)]):
        for name in by_offset[start]:
            regions.setdefault(name.value, []).append((start, end))
    return regions


def annotate_faces(tree: dict, payload: bytes, names) -> None:
    """Every sketch that lies on a face of the model gets "on_face": {"normal", "height": the plane of that face in mm,
    "face": its name as in end_face.py, or None when it doesn't read through}. A sketch on a reference plane has none."""
    sketches = [item for item in tree.get("features") or () if item.get("type") == "ProfileFeature" and item.get("sketch")]
    if not payload or not sketches:
        return
    regions, known = _regions(payload, names), {}
    for item in sketches:
        spans = regions.get(item["name"]) or []
        record = _face_record(payload, *spans[0]) if len(spans) == 1 else None
        if record is None:
            continue
        frame, height, behind = record
        face, marker = None, payload.find(_MARKER, behind, min(spans[0][1], behind + _NAME_WITHIN))
        if marker >= 0:
            prefix = payload[marker + 22:marker + 26]
            chain = _name_at(payload, marker + 18, prefix)
            if chain:
                if prefix not in known:
                    known[prefix] = all_names(payload, prefix)
                name = _name(chain[-1])
                face = {"name": name, "holders": [component["source"] for component in chain[:-1]],
                        "names": of_class(known[prefix], name)}
        item["sketch"]["on_face"] = {"normal": frame["rotation"][6:9], "height": height, "face": face}


def _support(model: dict) -> tuple:
    """The plane of a frame, whichever side it is seen from."""
    plane = _plane(model)
    return max(plane, tuple(-v + 0.0 for v in plane))


def annotate(tree: dict, payload: bytes, names) -> list[str]:
    if not payload:
        return []
    unresolved = {row.get("where") for row in tree.get("errors") or () if row.get("error") == UNRESOLVED}
    planes = {item["name"]: _support(item) for item in tree.get("features") or ()
              if item.get("kind") == "plane" and len(item.get("rotation") or ()) == 9 and item.get("origin")}
    regions = _regions(payload, names)
    placed = []
    for item in tree.get("features") or ():
        name = item.get("name")
        sketch = item.get("sketch")
        if (item.get("type") != "ProfileFeature" or not isinstance(sketch, dict) or not sketch.get("segments")
                or str(name).startswith("3DSketch")):
            continue
        spans = regions.get(name) or []
        if len(spans) != 1:
            continue
        had = sketch.get("to_model")
        frame = _face_frame(payload, *spans[0])
        if frame is not None:
            if had and _near(had, frame):
                continue
            sketch["face_frame"] = True
            item["parents"] = [parent for parent in item.get("parents") or () if planes.get(parent, _support(frame)) == _support(frame)]
        elif not had and (name in unresolved or sketch.get("face_plane_search")):
            found = [model for model in _frames(payload, *spans[0]) if not _origin_half_turn(model)]
            if not found or len({_plane(model) for model in found}) != 1:
                continue
            frame = found[-1]
        else:
            continue
        sketch["to_model"] = frame
        sketch["stored_transform_frame"] = True
        placed.append(name)
    if placed:
        tree["errors"] = [row for row in tree.get("errors") or ()
                          if not (row.get("where") in placed and row.get("error") == UNRESOLVED)]
    return placed
