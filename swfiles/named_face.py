# SPDX-License-Identifier: LGPL-2.1-or-later
"""The face a file names (sldtree/end_face.py), on the stored body and on the body as it is rebuilt."""

import Part

from . import fwedges

_SHELL = 65                     # a stored face id kept inside another one: (65, feature, stamp, 0, <face id>)


def _holders(values):
    out = []
    while values and values[0] == _SHELL and len(values) > 8:
        out.append(values[1])
        values = values[4:]
    return out


def stored(path, end_face):
    """The stored faces with this name, all on one surface; [] when there is none or the name could mean two."""
    faces = fwedges._stored(path) if path else None
    if faces is None:
        return []
    name = tuple(end_face["name"])
    kind = faces.types({tuple(other) for other in end_face["names"]}).get(name[3])
    found = [(index, own) for index, own in faces.by_key.get(name[:3], ()) if kind is None or own == kind]
    if len({own for _index, own in found}) > 1:
        return []               # an end face and a side with the same number
    found = [index for index, _own in found]
    held = [index for index in found if _holders(faces.values.get(index, ())) == list(end_face["holders"])]
    out = [shape for shape in map(faces.shape, held or found) if shape is not None]
    return out if out and all(fwedges._on_surface(shape, out[0]) for shape in out[1:]) else []


_WRAPPED = 55                   # a face of one feature made from a face of an earlier one: (55, feature, stamp, 0, <face id>)


def sheet(path, end_face):
    """The surface body an extrusion ends at, as one shell, when the picked face belongs to a surface feature (AX108B:
    Cut-Extrude10 up to Surface-Offset1). Its other faces come along: the extrusion ends at whichever it meets."""
    faces = fwedges._stored(path) if path else None
    if faces is None or len(end_face["holders"]) != 1:
        return None
    name, holder = tuple(end_face["name"])[:3], end_face["holders"][0]
    own = {index: values[:4] for index, values in faces.values.items() if values and values[0] == _WRAPPED and values[1] == holder}
    picked = {own[index] for index in own if faces.values[index][-4:] == name[:2] + (0,) + name[2:]}
    if len(picked) != 1:
        return None
    shapes = [faces.shape(index) for index in sorted(own) if own[index] in picked]
    if any(shape is None for shape in shapes):
        return None
    shell = Part.Shell(shapes)
    return shell if len(shell.Faces) == len(shapes) and not shell.isClosed() else None


def _points(face, steps=6):
    """Points spread over a face."""
    u0, u1, v0, v1 = face.ParameterRange
    rows = [(u0 + (u1 - u0) * (i + 0.5) / steps, v0 + (v1 - v0) * (j + 0.5) / steps) for i in range(steps) for j in range(steps)]
    return [face.valueAt(u, v) for u, v in rows if face.isPartOfDomain(u, v)]


def on(shape, stored_face):
    """["FaceN"] of shape that lie on the surface of stored_face. First those that hold most of it: two bosses of one
    height have their ends on one plane, and the extrusion has to follow the one that was picked. Then those without holes."""
    found = [(number, face) for number, face in enumerate(shape.Faces, 1)
             if type(face.Surface) is type(stored_face.Surface) and fwedges._on_surface(face, stored_face)]
    points = [Part.Vertex(point) for point in _points(stored_face)] if len(found) > 1 else []
    names = [(-sum(face.distToShape(point)[0] < 1e-3 for point in points), len(face.Wires), number) for number, face in found]
    return ["Face%d" % number for _held, _wires, number in sorted(names)]
