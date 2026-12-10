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

A plane whose record is found takes that point as its origin and that normal as its z axis. When the
normal is the z axis it already has (or its reverse), its x and y axes are kept (x reversed with z), so
Front, Top and Right do not change. Otherwise the x axis is the model axis least along the normal,
projected onto the plane. The plane is marked "stored_plane_record". A plane without a record, or with
two different ones, is left as it is.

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

from .frames import _feature_names

_RECORD = re.compile(rb"[\x01-\x40]\x00{13}(?:\xff\xff..(..)|.[\x80-\xff])", re.S)
_CLASS = re.compile(r"mo\w*(?:RefPln|Refplane)\w*_c")
_WINDOW = 340      # the record starts within this many bytes of the plane's name
_LIMIT = 10.0      # metres
_EPS = 1e-6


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
        found.append(([v * 1000.0 for v in point], list(normal)))
    keys = {tuple(round(v, 6) for v in p + n) for p, n in found}
    return found[0] if len(keys) == 1 else None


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
    by_offset, _by_object = _feature_names(payload, names)
    offsets = sorted(by_offset)
    regions = {}
    for index, start in enumerate(offsets):
        end = offsets[index + 1] if index + 1 < len(offsets) else len(payload)
        for name in by_offset[start]:
            regions.setdefault(name.value, []).append((start, end))
    placed = []
    for item in planes:
        spans = regions.get(item.get("name")) or []
        if len(spans) != 1:
            continue
        got = _record(payload, *spans[0])
        if got is None:
            continue
        point, normal = got
        rotation = _rotation(item.get("rotation"), normal)
        origin = [round(v, 9) + 0.0 for v in point]
        if origin == [0.0, 0.0, 0.0] and rotation == item.get("rotation"):
            continue
        item["origin"] = origin
        item["rotation"] = [round(v, 12) + 0.0 for v in rotation]
        item["stored_plane_record"] = True
        placed.append(item["name"])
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
