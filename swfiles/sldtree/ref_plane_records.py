# SPDX-License-Identifier: LGPL-2.1-or-later
"""Reference planes take the point and normal SOLIDWORKS stores for them.

normalize._plane gives every reference plane the default frame of its source id (Front, Top, Right),
and every user plane (Plane1, "lip plane"...) the identity frame at the origin. That is a placeholder:
clip2's Plane1 is the plane x = 10 mm, and its Mirror1 needs it.

In a plane's ResolvedFeatures region, SOLIDWORKS writes the plane's data object (class moFaceRefPlnData_c,
moFacePtRefPlnData_c, moDefaultRefPlnData_c, moLinePtRefPlnData_c, moConstraint...RefplaneData_c, or a
class reference to one of them). It starts after a u32 count and ten zero bytes, then six doubles: a
point on the plane and its unit normal, in metres. Across the corpus, 134 of 163 reference planes have
one in the first 340 bytes after the name. Every sketch the reader puts on one of these planes lies on
the decoded plane (59 of 59).

Behind the normal stands one byte: 0 for the model axes, or 1 and nine doubles, the plane's x, y and z axes
by column (_axes). A plane whose record is found takes that point as its origin and those axes, and is marked
"stored_plane_record". When the axes can't be read, the normal is its z axis: when that is the z axis it already
has (or its reverse), its x and y axes are kept (x reversed with z). Otherwise the x axis is the model axis least
along the normal, projected onto the plane. A plane without a record, or with two different ones, is left as it is.

The sketches on a plane with stored axes are checked against those axes (_place_sketches), and a sketch whose
support record names such a plane is put on it (_place_on_support). Both are marked "stored_plane_axes".

A Mirror whose parents name no plane takes the plane it references. A feature's reference to another
object is that object's id (u32) followed by a 4-byte stamp, the same wherever the object is referenced
(clip2's Mirror1 names Plane1 as 60 00 00 00 7f f0 9d 4d). In the corpus, the 4 mirrors with such a
reference found it: clamp Top Plane (already its parent), 1.Piston Right Plane, clip2 Plane1 and
robotlink2 Plane3. When exactly one plane is referenced, it goes first in the mirror's parents, as
the reader writes clamp's. The mirror is marked "stored_mirror_plane".
"""

from __future__ import annotations

import math
import re
import struct

from .frames import _SUPPORT_LEAD, _feature_names

_RECORD = re.compile(rb"[\x01-\x40]\x00{13}(?:\xff\xff..(..)|.[\x80-\xff])", re.S)
_CLASS = re.compile(r"mo\w*(?:RefPln|Refplane)\w*_c")
_WINDOW = 340      # the record starts within this many bytes of the plane's name
_LIMIT = 10.0      # metres
_EPS = 1e-6
_UNRESOLVED = "sketch support plane is unresolved"


def _record(payload: bytes, start: int, end: int):
    found = []
    for match in _RECORD.finditer(payload, start, min(end, start + _WINDOW + 16)):
        if match.start() - start > _WINDOW:
            break
        at = match.start() + 14
        if payload[at:at + 2] == b"\xff\xff":
            length = struct.unpack_from("<H", payload, at + 4)[0]
            name = payload[at + 6:at + 6 + length].decode("latin-1")
            if not 4 <= length <= 80 or not _CLASS.fullmatch(name):
                continue
            data = at + 6 + length
        else:
            data = at + 2
        if data + 48 > len(payload):
            continue
        values = struct.unpack_from("<6d", payload, data)
        if not all(math.isfinite(v) for v in values):
            continue
        point, normal = values[:3], values[3:]
        if abs(math.sqrt(sum(v * v for v in normal)) - 1.0) > _EPS or max(abs(v) for v in point) > _LIMIT:
            continue
        found.append(([v * 1000.0 for v in point], list(normal), _axes(payload, data + 48, normal)))
    keys = {tuple(round(v, 6) for v in p + n) for p, n, _axes_read in found}
    return found[0] if len(keys) == 1 else None


def _axes(payload, at, normal):
    """Rows x, y, z of the plane's own axes, or None: behind the normal, a byte 1 and nine doubles that hold the
    three axes by column. A byte 0 stands for the model axes."""
    if payload[at:at + 1] == b"\0" and max(abs(a - b) for a, b in zip(normal, (0.0, 0.0, 1.0))) <= _EPS:
        return [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
    if payload[at:at + 1] != b"\x01" or at + 73 > len(payload):
        return None
    m = struct.unpack_from("<9d", payload, at + 1)
    if not all(math.isfinite(v) for v in m):
        return None
    x, y, z = m[0::3], m[1::3], m[2::3]
    if (max(abs(a - b) for a, b in zip(z, normal)) > _EPS or abs(sum(v * v for v in x) - 1.0) > _EPS
            or max(abs(a - b) for a, b in zip(_cross(z, x), y)) > _EPS):
        return None
    return [round(v, 12) + 0.0 for v in (*x, *y, *z)]


def _foot(plane):
    """The model origin's foot on the plane: where SOLIDWORKS puts the origin of a sketch on it."""
    normal = plane["rotation"][6:9]
    away = sum(a * b for a, b in zip(plane["origin"], normal))
    return [round(away * n, 9) + 0.0 for n in normal]


def _loft_circle(tree, item):
    """One full circle about the sketch origin that only lofts use: the same circle in either frame."""
    drawn = [row for row in item["sketch"].get("segments") or () if not row.get("construction")]
    users = [row for row in tree["features"] if item["name"] in (row.get("parents") or ())
             or item["name"] in (row.get("loft_profile_candidates") or ())]
    return (len(drawn) == 1 and drawn[0].get("full_circle") and max(map(abs, drawn[0]["center"])) <= _EPS
            and users and all(row.get("kind") == "loft" for row in users))


def _place_sketches(tree, plane, before):
    """Put the sketches on a plane with stored axes on those axes. Two readings of a sketch are wrong there:

    * a sketch that names only its plane (no transform of its own) got the default frame of that plane. In a part
      whose template has other default planes (Front = the plane x = 0: Z is up) that is another plane;
    * a sketch whose own transform was read with rows and columns exchanged, so its axes are the transpose of the
      plane's. On a plane along two model axes that is the same plane seen from behind (the sketch mirrored); on a
      slanted plane it is another plane. When the transpose is the same matrix, only the origin is off the plane.

    SOLIDWORKS gives a sketch on a plane that plane's axes, and the model origin's foot on the plane as its origin."""
    axes, normal = plane["rotation"], plane["rotation"][6:9]
    away = sum(a * b for a, b in zip(plane["origin"], normal))
    transposed = [axes[i] for i in (0, 3, 6, 1, 4, 7, 2, 5, 8)]
    for item in tree.get("features") or ():
        frame = (item.get("sketch") or {}).get("to_model")
        if item.get("type") != "ProfileFeature" or item.get("parents") != [plane["name"]] or not frame:
            continue
        rotation = frame["rotation"]
        same = max(abs(a - b) for a, b in zip(rotation, axes)) <= _EPS
        if same and abs(sum(a * b for a, b in zip(frame["origin"], normal)) - away) <= _EPS:
            continue
        exchanged = max(abs(a - b) for a, b in zip(rotation, transposed)) <= _EPS
        if exchanged and not same and _loft_circle(tree, item):
            continue        # FreeCAD 26.3 does not come back from comparing CrutchPart4's twisted loft with the file's
        if same or (rotation, frame["origin"]) == before or exchanged:
            item["sketch"]["to_model"] = {**frame, "rotation": list(axes), "origin": _foot(plane)}
            item["sketch"]["stored_plane_axes"] = True


def _support_id(payload: bytes, start: int, end: int, by_object) -> int | None:
    """The object a sketch was made on: the u32 behind the last support lead of its region. Since SOLIDWORKS 2024
    the file's release (17000, 18000, 19000...) stands in between."""
    found = None
    cursor = payload.find(_SUPPORT_LEAD, start)
    while 0 <= cursor and cursor + len(_SUPPORT_LEAD) + 8 <= end:
        value, following = struct.unpack_from("<2I", payload, cursor + len(_SUPPORT_LEAD))
        if 17000 <= value <= 60000 and value % 500 == 0 and by_object.get(value) is None:
            value = following
        found = value or found
        cursor = payload.find(_SUPPORT_LEAD, cursor + 1)
    return found


def _place_on_support(tree, planes, payload, regions, by_object):
    """A sketch whose support record names a plane lies on that plane. Used where the reader found no frame for the
    sketch, or took the plane of the record before it. In 310 of 313 sketches that the reader had on a plane, the
    support record names the same plane; in the other three (AX-022, AX-110C and AX.106 C of the CAD-CUA set) the
    stored solid has the sketch's edges on the plane of the support record."""
    placed = []
    for item in tree.get("features") or ():
        name, sketch = item.get("name"), item.get("sketch")
        if (item.get("type") != "ProfileFeature" or not isinstance(sketch, dict) or not sketch.get("segments")
                or str(name).startswith("3DSketch") or len(regions.get(name) or ()) != 1):
            continue
        record = by_object.get(_support_id(payload, *regions[name][0], by_object))
        plane = planes.get(record.value) if record is not None else None
        parents = item.get("parents") or []
        if plane is None or parents == [plane["name"]] or (parents or sketch.get("to_model")) and not (
                len(parents) == 1 and parents[0] in planes):
            continue
        item["parents"] = [plane["name"]]
        sketch["to_model"] = {"rotation": list(plane["rotation"]), "origin": _foot(plane), "scale": 1.0}
        sketch["stored_plane_axes"] = True
        sketch.pop("face_plane_search", None)
        placed.append(name)
    if placed:
        tree["errors"] = [row for row in tree.get("errors") or ()
                          if not (row.get("where") in placed and row.get("error") == _UNRESOLVED)]


def _unit(v):
    length = math.sqrt(sum(c * c for c in v))
    return [c / length for c in v]


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def _rotation(current, normal):
    """Rows: x, y, z axes in model space (as the rebuilder reads a plane's rotation)."""
    if current and len(current) == 9:
        z = current[6:9]
        along = sum(a * b for a, b in zip(z, normal))
        if abs(abs(along) - 1.0) <= _EPS:
            sign = 1.0 if along > 0 else -1.0
            x = [sign * v for v in current[0:3]]
            return [v + 0.0 for v in x + list(current[3:6]) + [sign * v for v in z]]
    axis = min(range(3), key=lambda i: abs(normal[i]))
    ref = [1.0 if i == axis else 0.0 for i in range(3)]
    x = _unit([r - sum(a * b for a, b in zip(ref, normal)) * n for r, n in zip(ref, normal)])
    y = _cross(normal, x)
    return [v + 0.0 for v in x + y + list(normal)]


def annotate(tree: dict, payload: bytes, names) -> list[str]:
    planes = [item for item in tree.get("features") or () if item.get("type") == "RefPlane"]
    if not payload or not planes:
        return []
    by_offset, by_object = _feature_names(payload, names)
    offsets = sorted(by_offset)
    regions = {}
    for index, start in enumerate(offsets):
        end = offsets[index + 1] if index + 1 < len(offsets) else len(payload)
        for name in by_offset[start]:
            regions.setdefault(name.value, []).append((start, end))
    placed, known = [], {}
    for item in planes:
        spans = regions.get(item.get("name")) or []
        if len(spans) != 1:
            continue
        got = _record(payload, *spans[0])
        if got is None:
            continue
        point, normal, axes = got
        before = item.get("rotation"), item.get("origin")
        rotation = axes or _rotation(item.get("rotation"), normal)
        origin = [round(v, 9) + 0.0 for v in point]
        if axes is not None and item.get("name"):
            known[item["name"]] = item
        if origin == [0.0, 0.0, 0.0] and rotation == item.get("rotation"):
            continue
        item["origin"] = origin
        item["rotation"] = [round(v, 12) + 0.0 for v in rotation]
        item["stored_plane_record"] = True
        placed.append(item["name"])
        if axes is not None and item.get("name"):
            _place_sketches(tree, item, before)
    _place_on_support(tree, known, payload, regions, by_object)
    return placed


def _stamp(payload: bytes, object_id: int):
    counts = {}
    key = struct.pack("<I", object_id)
    cursor = 0
    while True:
        at = payload.find(key, cursor)
        if at < 0 or at + 8 > len(payload):
            break
        cursor = at + 1
        stamp = payload[at + 4:at + 8]
        if stamp[3] >= 0x30 and stamp[2]:
            counts[stamp] = counts.get(stamp, 0) + 1
    return max(counts, key=counts.get) if counts else None


def annotate_mirror_planes(tree: dict, payload: bytes, names) -> list[str]:
    features = tree.get("features") or ()
    planes = [item["name"] for item in features if item.get("type") == "RefPlane"]
    mirrors = [item for item in features if item.get("type") == "MirrorPattern"
               and not any(parent in planes for parent in item.get("parents") or ())]
    if not payload or not planes or not mirrors:
        return []
    by_offset, by_object = _feature_names(payload, names)
    ids = {record.value: object_id for object_id, record in by_object.items() if record is not None}
    offsets = sorted(by_offset)
    regions = {}
    for index, start in enumerate(offsets):
        end = offsets[index + 1] if index + 1 < len(offsets) else len(payload)
        for name in by_offset[start]:
            regions.setdefault(name.value, []).append((start, end))
    keys = {}
    for plane in planes:
        if plane in ids:
            stamp = _stamp(payload, ids[plane])
            if stamp is not None:
                keys[plane] = struct.pack("<I", ids[plane]) + stamp
    placed = []
    for mirror in mirrors:
        spans = regions.get(mirror.get("name")) or []
        if len(spans) != 1:
            continue
        start, end = spans[0]
        found = [plane for plane, key in keys.items() if payload.find(key, start, end) >= 0]
        if len(found) != 1:
            continue
        mirror["parents"] = [found[0]] + list(mirror.get("parents") or [])
        mirror["stored_mirror_plane"] = found[0]
        placed.append(mirror["name"])
    return placed


__all__ = ["annotate", "annotate_mirror_planes"]
