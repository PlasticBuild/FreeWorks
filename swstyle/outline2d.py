# SPDX-License-Identifier: LGPL-2.1-or-later
"""A closed flat outline moved out or in, the right way round.

FreeCAD's makeOffset2D(d) moves a closed wire out for d > 0. For a wire of one full circle it can go the other way,
depending on how the circle runs in its wire: the rim of a round hole made from above, of a pipe that was cut, of a
ring that a flat cut left. Nothing tells; the ring, the draft or the plate made from it is wrong by twice the distance.
Use moved() wherever the wire can come from a solid's face or from a cut, not only straight from a sketch.
"""

import Part


def moved(wire, by, join=2):
    """The closed flat wire moved out by that much (in: less than 0) in its plane. join: 2 keeps corners sharp, 0 rounds
    them. ValueError when nothing is left of it."""
    if abs(by) < 1e-12:
        return wire.copy()
    area = Part.Face(wire).Area
    for way in (by, -by):
        try:
            got = wire.makeOffset2D(way, join, False, False, False)
        except Exception:           # nothing left of it that way
            continue
        if len(got.Wires) == 1 and got.Wires[0].isClosed() and (Part.Face(got.Wires[0]).Area > area) == (by > 0):
            return got.Wires[0]
    raise ValueError("the outline cannot be moved by %g" % by)
