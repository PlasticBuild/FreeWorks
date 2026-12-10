# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the six shared points of the measured native obround's outer loop, in metres."""
from math import dist, isfinite
from struct import unpack_from

from ..native_body_position import require
from .raw_array_sketches import _point, _record_heads, _segment, _tables


def stock_outline(owned):
    tables = _tables(owned, _record_heads(owned))
    groups = [i for i, (_, _, points) in enumerate(tables) if points]
    require(len(groups) == 1, "The stock sketch has a different point table")
    groups = tables[groups[0]:]
    require([(len(rows), is_points) for _, rows, is_points in groups] == [(8,True),(2,False),(3,False)],
            "The stock sketch has a different line or arc table")
    points, lines, arcs = (rows for _, rows, _ in groups)
    decoded = [_point(owned, pos) for pos in points]
    require(None not in decoded, "The stock sketch contains unknown point records")
    curves = [_segment(owned, pos, decoded) for pos in (*lines, *arcs)]
    require([curve.get("kind") if curve else None for curve in curves] == ["line","line","arc","arc","arc"]
            and not any(curve["construction"] for curve in curves),
            "Unknown stock-sketch curves or construction geometry")
    ends = [unpack_from("<HH", owned, offset+64) for offset in (*lines,*arcs)]
    centers = [unpack_from("<H", owned, offset+84)[0] for offset in arcs]
    require(ends == [(0,1),(3,4),(1,3),(4,0),(7,7)] and centers == [2,5,6]
            and all(unpack_from("<i",owned,offset+80)[0] == 1 for offset in arcs),
            "Unexpected native stock sketch selections")
    coords = tuple(unpack_from("<2d", owned, offset+66) for offset in points[:6])
    require(all(isfinite(v) for point in coords for v in point) and
            all(abs(dist(coords[c],coords[a])-dist(coords[c],coords[b])) < 1e-12
                and dist(coords[c],coords[a]) > 0 for c,a,b in ((2,1,3),(5,4,0))),
            "The stock sketch's shared endpoints disagree with its circular arcs")
    return coords
