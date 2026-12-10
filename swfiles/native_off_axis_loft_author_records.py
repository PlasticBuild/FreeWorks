# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write an exact ruled wall for two aligned circular Loft sections."""

from math import hypot, sqrt
from struct import pack_into, unpack_from

from . import native_loft_records as records
from .sw2fc import xtgeom


def aligned_wall(parts, profiles):
    """Replace the measured polynomial wall with a rational circle at each end."""
    partition = parts[records.PARTITION]
    size, = unpack_from("<I", partition, 20)
    raw, end = records._unframe(partition, 0, "partition", size)
    decode = records.reader()["decode"]
    graph = decode(records.xt, raw)
    records.require(graph.encode(records.xt) == raw, "Cannot reproduce the Loft partition")
    native = records.xt.parse(raw, binary=True)
    wall, = (node for node in native.nodes.values() if node.name == "B_SURFACE")
    surface, structure = xtgeom.nurbs_surface(native, wall)
    records.require((surface.pu, surface.pv, surface.nu, surface.nv) == (3, 1, 66, 2)
                    and not surface.rational, "Unexpected Loft source wall")

    history = bytearray(parts[records.HISTORY])
    select = history.index(records._BLEND) + records.LOFT_PROFILE_POINTS
    lower_pick = unpack_from("<3d", history, select)
    records.require(all(records.near(a, b) for a, b in zip(lower_pick, surface.eval(0., 0.), strict=True)),
                    "The Loft selection does not start at the circular seam")
    cx, cy, _, radius = profiles[0]
    x, y = lower_pick[0] - cx, lower_pick[1] - cy
    length = hypot(x, y)
    records.require(records.near(radius, length), "The Loft selection is off its original circle")
    x, y = x / length, y / length
    corners = ((x, y), (-y, x), (-x, -y), (y, -x), (x, y))
    weighted_poles = []
    for (a, b), (c, d) in zip(corners[:-1], corners[1:], strict=True):
        weighted_poles.extend(((a, b, 1.), (a + c, b + d, sqrt(.5))))
    weighted_poles.append((*corners[-1], 1.))
    coordinates = []
    for nx, ny, weight in weighted_poles:
        for cx, cy, z, radius in profiles:
            coordinates.extend(((cx + nx * radius) * weight, (cy + ny * radius) * weight, z * weight, weight))

    changed = set()

    def field(index, name, value):
        node = graph.nodes[index]
        if graph.value(node, name) != value:
            graph.set_value(node, name, value)
            changed.add((index, name))

    def array(index, name, values):
        field(index, name, values)
        graph.nodes[index].length = len(values)

    for key, value in (("u_periodic", False), ("u_degree", 2), ("n_u_vertices", 9),
                       ("n_u_knots", 5), ("rational", True), ("u_knot_type", 5), ("vertex_dim", 4)):
        field(structure.index, key, value)
    array(structure["bspline_vertices"], "vertices", coordinates)
    array(structure["u_knot_mult"], "mult", [3, 2, 2, 2, 3])
    array(structure["u_knots"], "knots", [0., .25, .5, .75, 1.])

    cx, cy, height, radius = profiles[1]
    seam = cx + x * radius, cy + y * radius, height
    wall_trims = []
    for trim in native.nodes.values():
        if trim.name == "TRIMMED_CURVE":
            carrier = native[trim["basis_curve"]]
            if carrier.name == "SP_CURVE" and carrier["surface"] == wall.index:
                wall_trims.append(trim)
    upper_trim, = [trim for trim in wall_trims if records.near(trim["point_1"][2], height)]
    records.require(len(wall_trims) == 2 and
                    all(records.near(a, b) for a, b in zip(upper_trim["point_1"], surface.eval(0., 1.), strict=True)),
                    "Cannot bind the Loft wall's upper circular trim")
    for key in ("point_1", "point_2"):
        field(upper_trim.index, key, list(seam))
    pack_into("<3d", history, select + 24, *seam)
    rewritten = graph.encode(records.xt)
    records.require(records.graph_diff(decode(records.xt, raw), decode(records.xt, rewritten)).keys() == changed,
                    "An unowned field changed while writing the Loft wall")
    return {
        records.PARTITION: records._frame(rewritten) + partition[end:],
        records.HISTORY: bytes(history),
    }
