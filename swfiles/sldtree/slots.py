# SPDX-License-Identifier: LGPL-2.1-or-later
"""Bind measured native straight-slot aggregates to curves and parameters."""

from math import atan2, cos, dist, isclose, pi, sin
from struct import pack, unpack_from


_SLOT = b"\xff\xff\x01\x00\x08\x00sgSlot_c"
_CURRENT = b"\xff\xff\x1f\x00\x03"
_ORIGIN = b"\xff\xfe\xff\x0d" + "Point1@Origin".encode("utf-16-le")
_DISTANCE = 1
_RADIAL = 3
_POINT_TOLERANCE = 1e-6


def _near(left, right):
    return isclose(left, right, rel_tol=1e-9, abs_tol=_POINT_TOLERANCE)


def _point(left, right):
    return dist(left, right) <= _POINT_TOLERANCE


def _slot_records(data, first, end):
    at = first
    while (at := data.find(_SLOT, at, end)) >= 0:
        descriptor = at + len(_SLOT)
        at = descriptor
        head = descriptor + 8
        if head + 144 > end or data[head:head+5] != _CURRENT:
            continue
        if (data[head+23:head+29] != b"\x05\0\x01\0\x01\0"
                or data[head+31:head+39] != b"\0\0\x80\xbf\0\0\x04\0"
                or unpack_from("<d", data, head+48)[0] != 1):
            continue
        cells = tuple(unpack_from("<HHiI", data, head+72+i*12) for i in range(6))
        if any(tag < 0x8000 or tag == 0xffff or mark != -1 or tail != 0 for tag, _, mark, tail in cells):
            continue
        classes, indices = (tuple(values) for values in zip(*(cell[:2] for cell in cells), strict=True))
        if (classes[0] == classes[2] == classes[3] and classes[4] == classes[5]
                and len({classes[0], classes[1], classes[4]}) == 3
                and len({indices[0], indices[2], indices[3]}) == 3 and indices[4] != indices[5]):
            yield descriptor, classes, indices


def _touches(left, right):
    return any(_point(left[a], right[b]) for a in ("start", "end") for b in ("start", "end"))


def _outward(arc, other, radius):
    center = arc["center"]
    if arc.get("full_circle") or not _near(dist(arc["start"], arc["end"]), 2*radius):
        return False
    heading = atan2(arc["start"][1]-center[1], arc["start"][0]-center[0])
    midpoint = heading + arc.get("direction", 1)*pi/2
    return _near(cos(midpoint)*(center[0]-other[0]) + sin(midpoint)*(center[1]-other[1]), dist(center, other))


def _dimensions(data, scalars, names, first, limit, classes, indices, points, centers, rails, arcs):
    result = {"span": [], "radius": [], "diameter": [], "overall": []}
    span = dist(*centers)
    radius = arcs[0]["radius"]
    for scalar in scalars:
        value = scalar.offset
        if not first < value < limit-68 or scalar.object_id is None or scalar.value <= 0:
            continue
        for tail in (43, 44):
            at = value+tail
            if data[at-8:at] != b"\x02\0\0\0\0\0\0\0":
                continue
            kind = unpack_from("<I", data, at-12)[0]
            left, right = (unpack_from("<HHiI", data, at+12*i) for i in range(2))
            # Main scalar only. The adjacent preview scalar carries role 1.
            if left[2:] != (-1, 0):
                continue
            amount = scalar.value*1000
            role = None
            if kind == _DISTANCE and left[0] == right[0] == classes[1] and right[2:] == (-1, 0):
                if any(cell[1] >= len(points) or points[cell[1]] is None for cell in (left, right)):
                    continue
                a, b = (points[cell[1]] for cell in (left, right))
                span_pairs = [centers, *((rail["start"], rail["end"]) for rail in rails)]
                if _near(amount, span) and any(
                    (_point(a, p) and _point(b, q)) or (_point(a, q) and _point(b, p)) for p, q in span_pairs
                ):
                    role = "span"
                elif _near(amount, 2*radius) and any(
                    (_point(a, arc["start"]) and _point(b, arc["end"]))
                    or (_point(a, arc["end"]) and _point(b, arc["start"])) for arc in arcs
                ):
                    role = "diameter"
                elif _near(amount, radius) and any(
                    (_point(a, arc["center"]) and (_point(b, arc["start"]) or _point(b, arc["end"])))
                    or (_point(b, arc["center"]) and (_point(a, arc["start"]) or _point(a, arc["end"]))) for arc in arcs
                ):
                    role = "radius"
                elif _near(amount, span+2*radius):
                    # An overall length uses the two extrema on the slot axis.
                    left_center, right_center = centers
                    axis = tuple((y-x)/span for x,y in zip(left_center,right_center,strict=True))
                    ends = (tuple(p-radius*v for p,v in zip(left_center,axis,strict=True)),
                            tuple(p+radius*v for p,v in zip(right_center,axis,strict=True)))
                    if (_point(a, ends[0]) and _point(b, ends[1])) or (_point(a, ends[1]) and _point(b, ends[0])):
                        role = "overall"
            elif (kind == _DISTANCE and left[0] == right[0] == classes[4] and right[2:] == (-1, 0)
                    and {left[1], right[1]} == set(indices[4:]) and _near(amount, span)):
                role = "span"
            elif (kind == _RADIAL and left[0] == classes[4] and right[1:] == (0x777f, -2, 0xffffffff)
                    and left[1] in indices[4:] and _near(amount, radius)):
                role = "radius"
            elif (kind == _DISTANCE and left[0] == right[0] == classes[0] and right[2:] == (-1, 0)
                    and {left[1],right[1]} == set(indices[2:4]) and _near(amount, 2*radius)):
                role = "diameter"
            if role is not None:
                name = names.get(scalar.name_offset)
                if name:
                    result[role].append({"name": name, "system_value": scalar.value, "driving": True,
                                         "native_scalar_id": scalar.object_id})
                break
    return {role: hits[0] for role, hits in result.items() if len(hits) == 1}


def _origin_midpoint(data, first, until, point_offsets, point_index, point_tag):
    # A projected origin and an explicit coincident relation are both required.
    external = [i for i,(low,high) in enumerate(zip(point_offsets,point_offsets[1:]))
                if data.find(_ORIGIN,low,high) >= 0]
    if len(external) != 1 or external[0] == point_index:
        return False
    header = pack("<IIHI",9,2,0,0xfffe)
    point_a = pack("<HHiI",point_tag,external[0],-1,0)
    point_b = pack("<HHiI",point_tag,point_index,-1,0)
    return any(data.find(pack("<8xi",-1)+bytes(pad)+header+a+b, first,until) >= 0
               for pad in (16,17) for a,b in ((point_a,point_b),(point_b,point_a)))


def _roster(tables, kind):
    return [table for table in tables if {item["kind"] for item in table if item is not None} == {kind}]


def assemble_slots(data, first_offset, end, point_offsets, points, tables, names, scalars):
    """Resolve the native slot's three line, one midpoint and two arc handles."""
    lines, arcs = _roster(tables,"line"), _roster(tables,"arc")
    if len(lines) != 1 or len(arcs) != 1:
        return []
    line_table, arc_table = lines[0], arcs[0]
    names_by_offset = {name.offset: name.value for name in names}
    slots = []
    for at, classes, indices in _slot_records(data, first_offset, end):
        axis_i, midpoint_i, first_rail, second_rail, first_arc, second_arc = indices
        if (midpoint_i >= len(points) or points[midpoint_i] is None
                or max(axis_i,first_rail,second_rail) >= len(line_table) or max(first_arc,second_arc) >= len(arc_table)):
            continue
        axis = line_table[axis_i]
        rails = [line_table[i] for i in (first_rail,second_rail)]
        caps = [arc_table[i] for i in (first_arc,second_arc)]
        if (axis is None or not axis["construction"] or any(item is None or item["construction"] for item in rails+caps)
                or not all(_touches(rail,cap) for rail in rails for cap in caps)):
            continue
        centers = tuple(arc["center"] for arc in caps)
        midpoint = [(a+b)/2 for a,b in zip(*centers,strict=True)]
        if not _point(points[midpoint_i],midpoint) or not (
            (_point(axis["start"],centers[0]) and _point(axis["end"],centers[1]))
            or (_point(axis["start"],centers[1]) and _point(axis["end"],centers[0]))
        ):
            continue
        span = dist(*centers)
        radius = caps[0]["radius"]
        if (span <= _POINT_TOLERANCE or radius <= _POINT_TOLERANCE or not _near(radius, caps[1]["radius"])
                or any(not _near(dist(rail["start"], rail["end"]), span) for rail in rails)
                or not _outward(caps[0],centers[1],radius) or not _outward(caps[1],centers[0],radius)):
            continue
        order = (rails[0],caps[0],rails[1],caps[1])
        slots.append({"boundary": [segment["index"] for segment in order], "centers": [list(p) for p in centers],
                      "axis": axis["index"],
                      "origin_midpoint": _point(midpoint,(0,0,0)) and _origin_midpoint(
                          data, first_offset, at, point_offsets, midpoint_i, classes[1]),
                      "dimensions": _dimensions(data, scalars, names_by_offset, first_offset, at,
                                                classes, indices, points, centers, rails, caps)})
    return slots
