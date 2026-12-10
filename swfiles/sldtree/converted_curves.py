# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read converted entities and fit splines from legacy sketch record lists (SOLIDWORKS 2009 and later files).

A converted entity (Convert Entities, or the source chain of a Fit Spline) is an external curve
record. It keeps a copy of its geometry after ``u32 -1, u16 0``: the class ``moLineBackedUpData_c``
or ``moArcBackedUpData_c`` (declared, or referred to by its class tag), then two points, each a
class tag and three doubles in metres. An arc then has 8 zero bytes, its sense (``i32 +-1``) and its
center point. The record then names its source, for example ``Line3@Sketch1``.

A spline record keeps ``cptsSplineList_c`` with the knot count, the knots, the pole count and the
poles (three doubles each, metres). The degree is knots - poles - 1. The knots are flat: a closed
spline repeats its first poles at the end and runs over ``knots[degree]..knots[poles]``.
"""
from __future__ import annotations

import math
import struct

_LINE = b"moLineBackedUpData_c"
_ARC = b"moArcBackedUpData_c"
_SPLINE = b"cptsSplineList_c"
_LEAD = b"\xff\xff\xff\xff\x00\x00"
_DECLARE = b"\xff\xff\x01\x00"
_TOLERANCE_MM = 1.0e-6


def _point(payload, at):
    """(x, y) in mm of a tagged point at ``at``, or None."""
    if at + 26 > len(payload):
        return None
    tag = struct.unpack_from("<H", payload, at)[0]
    if not tag & 0x8000 or tag == 0xFFFF:
        return None
    x, y, z = struct.unpack_from("<3d", payload, at + 2)
    if not all(math.isfinite(v) for v in (x, y, z)) or abs(z) > 1.0e-12:
        return None
    return x * 1000.0, y * 1000.0, 0.0


def _backup(payload, start, end, tags):
    """(kind, body offset) of the backed-up geometry in an external record."""
    at = payload.find(_LEAD, start, end)
    while at >= 0:
        body = at + len(_LEAD)
        for kind, name in (("line", _LINE), ("arc", _ARC)):
            declaration = _DECLARE + struct.pack("<H", len(name)) + name
            if payload.startswith(declaration, body):
                return kind, body + len(declaration)
        if body + 2 <= end:
            tag = struct.unpack_from("<H", payload, body)[0]
            if tag in tags:
                return tags[tag], body + 2
        at = payload.find(_LEAD, at + 1, end)
    return None


def class_tags(payload):
    """Class tags of the two backed-up classes: the classes are numbered in declaration order."""
    tags = {}
    for kind, name in (("line", _LINE), ("arc", _ARC)):
        declaration = _DECLARE + struct.pack("<H", len(name)) + name
        at = payload.find(declaration)
        if at < 0:
            continue
        # The first record that refers to the class instead of declaring it holds the tag: it is
        # the u16 after the lead in a later converted record whose layout matches this kind.
        cursor = at + len(declaration)
        while True:
            lead = payload.find(_LEAD, cursor)
            if lead < 0:
                break
            body = lead + len(_LEAD)
            tag = struct.unpack_from("<H", payload, body)[0] if body + 2 <= len(payload) else 0
            if (tag & 0x8000 and tag != 0xFFFF and _point(payload, body + 2) is not None
                    and _point(payload, body + 28) is not None
                    and kind == _layout(payload, body + 2)):
                tags.setdefault(tag, kind)
                break
            cursor = lead + 1
    return tags


def _layout(payload, body):
    """'arc' when the two points are followed by 8 zero bytes, a sense and a center point."""
    after = body + 52
    if (after + 12 <= len(payload) and payload[after:after + 8] == bytes(8)
            and struct.unpack_from("<i", payload, after + 8)[0] in (-1, 1)
            and _point(payload, after + 12) is not None):
        return "arc"
    return "line"


def converted_curve(payload, start, end, tags):
    """The construction line or arc an external record keeps a copy of, or None."""
    found = _backup(payload, start, end, tags)
    if found is None:
        return None
    kind, body = found
    first, second = _point(payload, body), _point(payload, body + 26)
    if first is None or second is None or _layout(payload, body) != kind:
        return None
    if kind == "line":
        if math.dist(first, second) <= _TOLERANCE_MM:
            return None
        return {"kind": "line", "construction": True, "start": list(first), "end": list(second)}
    sense = struct.unpack_from("<i", payload, body + 60)[0]
    center = _point(payload, body + 64)
    r1, r2 = math.dist(first, center), math.dist(second, center)
    if r1 <= _TOLERANCE_MM or abs(r1 - r2) > _TOLERANCE_MM * max(1.0, r1):
        return None
    full = math.dist(first, second) <= _TOLERANCE_MM
    return {"kind": "arc", "construction": True, "center": list(center), "start": list(first),
            "end": list(first) if full else list(second), "radius": r1, "full_circle": full,
            "direction": sense}


def _de_boor(knots, poles, degree, u):
    span = degree
    while span < len(poles) - 1 and knots[span + 1] <= u:
        span += 1
    d = [list(poles[j + span - degree]) for j in range(degree + 1)]
    for r in range(1, degree + 1):
        for j in range(degree, r - 1, -1):
            i = j + span - degree
            den = knots[i + degree + 1 - r] - knots[i]
            a = 0.0 if den == 0 else (u - knots[i]) / den
            d[j] = [(1 - a) * p + a * q for p, q in zip(d[j - 1], d[j])]
    return d[degree]


def spline_curve(payload, start, end, construction):
    """A spline record's B-spline (knots, poles in mm) and points on it, or None."""
    at = payload.find(_DECLARE + struct.pack("<H", len(_SPLINE)) + _SPLINE, start, end)
    if at < 0:
        return None
    for count_at in range(at + 22, min(end, at + 400) - 4):
        knots_count = struct.unpack_from("<I", payload, count_at)[0]
        if not 8 <= knots_count <= 4096 or count_at + 4 + knots_count * 8 + 4 > end:
            continue
        knots = list(struct.unpack_from("<%dd" % knots_count, payload, count_at + 4))
        if not all(math.isfinite(k) for k in knots) or any(b < a for a, b in zip(knots, knots[1:])):
            continue
        poles_at = count_at + 4 + knots_count * 8
        poles_count = struct.unpack_from("<I", payload, poles_at)[0]
        degree = knots_count - poles_count - 1
        if not 1 <= degree <= 5 or poles_at + 4 + poles_count * 24 > end:
            continue
        raw = struct.unpack_from("<%dd" % (poles_count * 3), payload, poles_at + 4)
        if not all(math.isfinite(v) for v in raw) or any(abs(raw[i + 2]) > 1.0e-12 for i in range(0, len(raw), 3)):
            continue
        poles = [(raw[i] * 1000.0, raw[i + 1] * 1000.0, 0.0) for i in range(0, len(raw), 3)]
        low, high = knots[degree], knots[poles_count]
        if not high > low:
            continue
        breaks = sorted({k for k in knots[degree:poles_count + 1]})
        params = []
        for a, b in zip(breaks, breaks[1:]):
            params += [a, (a + b) / 2]
        params.append(high)
        through = [_de_boor(knots, poles, degree, min(max(u, low), high)) for u in params]
        closed = math.dist(through[0], through[-1]) <= _TOLERANCE_MM
        return {"kind": "spline", "construction": construction, "through_points": through,
                "closed": closed,
                "bspline": {"degree": degree, "knots": knots, "poles": [list(p) for p in poles],
                            "range": [low, high]}}
    return None


__all__ = ["class_tags", "converted_curve", "spline_curve"]
