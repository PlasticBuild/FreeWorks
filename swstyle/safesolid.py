# SPDX-License-Identifier: LGPL-2.1-or-later
"""Part.Solid, which ends FreeCAD without a message when what it gets has no shell in it: two faces that do not touch,
for one, are joined to a Compound without a shell. No "except" sees that. Here it is an error like any other.
Use solid() wherever the faces come from a pick, a file or a sewing, and nothing before it looked at the shells."""
import Part


def solid(shape):
    if shape is None or shape.isNull() or not shape.Shells:
        raise RuntimeError("These faces do not touch, so they do not make a body.")
    return Part.Solid(shape)
