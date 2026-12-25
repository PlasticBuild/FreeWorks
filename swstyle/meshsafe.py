# SPDX-License-Identifier: LGPL-2.1-or-later
"""A body cut into triangles with no face missing: STL, 3MF, AMF, OBJ, PLY, VRML, glTF, Print3D and the slicers.

OpenCASCADE leaves a face out of some bodies, or draws a spike far away from them, at some settings and says nothing
(BucketLink2 of FreeCAD's own AssemblyExample at 0.2 mm and 8 degrees lost 41 % of its surface). The triangles are
compared with the body, and cut again a little finer until they agree."""
import math
import time

import FreeCAD as App

PATIENCE = 20.0         # seconds for the extra tries of one body
MANY = 2000             # faces: making the copy of a body with more takes over 20 s, and can't be stopped
FAR = 0.1               # a coarse mesh of round faces has up to some percent less surface than the body


def _cut(shape, linear, angular, segments):
    import MeshPart
    return MeshPart.meshFromShape(Shape=shape, LinearDeflection=linear, AngularDeflection=angular, Relative=False,
                                  Segments=segments)


def closed(mesh):
    """No open edge: each edge is used as often one way as the other (so bodies that touch along an edge are closed)."""
    if not mesh.CountFacets:
        return False
    if mesh.isSolid():
        return True
    import numpy as np
    tris = np.array(mesh.Topology[1], dtype=np.int64)
    a, b = tris[:, (0, 1, 2)].ravel(), tris[:, (1, 2, 0)].ravel()
    _edges, where = np.unique(np.minimum(a, b) * (int(tris.max()) + 1) + np.maximum(a, b), return_inverse=True)
    return not np.bincount(where.ravel(), weights=np.where(a < b, 1, -1)).any()


def _faults(shape, mesh):
    """(an open edge in a closed solid body, how far the surface is off), smaller is better."""
    area = shape.Area
    solid = bool(shape.Solids) and len(shape.Faces) == sum(len(s.Faces) for s in shape.Solids)
    return solid and not closed(mesh) and all(s.isClosed() for s in shape.Shells), abs(mesh.Area - area) / area if area else 0.0


def _good(faults):
    return not faults[0] and faults[1] < FAR


def _best(shape, linear, angular, segments=False):
    """(mesh, linear, angular, faults) with the settings asked for, or the nearest finer ones that miss nothing."""
    mesh = _cut(shape, linear, angular, segments)
    best = (mesh, linear, angular, _faults(shape, mesh))
    if _good(best[3]):
        return best
    start = time.time()
    for part, angle in ((4, angular), (4, angular * 1.5), (10, angular), (4, max(angular, 0.5)), (10, max(angular, 0.5))):
        mesh = _cut(shape.copy(True, False), linear / part, angle, segments)        # a copy without the triangles it has
        faults = _faults(shape, mesh)
        if faults < best[3]:
            best = (mesh, linear / part, angle, faults)
        if _good(faults) or time.time() - start > PATIENCE:
            break
    return best


def _closed_up(shape, linear, angular, segments, best):
    """(mesh, faults) once more for a closed body whose mesh stayed open, from copies of it with nearly touching lines
    made one. best: what there is so far."""
    small, start = shape.BoundBox.DiagonalLength * 1e-4, time.time()
    if len(shape.Faces) > MANY:
        return best
    for near in (0.003, 0.01):
        if time.time() - start > PATIENCE:
            return best
        joined = _joined(shape, min(near, small))
        if joined is None or segments and not _same_faces(joined, shape):       # one segment for each face, in order
            continue
        for part in (1, 4):
            if time.time() - start > PATIENCE:
                return best
            mesh = _cut(joined.copy(True, False), linear / part, angular, segments)
            faults = _faults(shape, mesh)
            if faults < best[1]:
                best = (mesh, faults)
            if _good(faults):
                return best
    return best


def _same_faces(joined, shape):
    ours, theirs = joined.Faces, shape.Faces
    return len(ours) == len(theirs) and all(
        abs(a.Area - b.Area) <= 1e-3 * b.Area + 1e-6 and
        (a.CenterOfMass - b.CenterOfMass).Length <= 0.01 * math.sqrt(b.Area) + 0.01
        for a, b in zip(ours, theirs))


def _joined(shape, near):
    """A copy of a solid body for its triangles only, with what lies closer together than near (mm) made one. OpenCASCADE
    draws nothing of a flat face whose outline all but touches itself, at any setting. None when it can't be made."""
    import Part
    try:
        faces = shape.Faces
        out = faces[0].generalFuse(faces[1:], near)[0].Faces
        if len(out) < len(faces) or abs(sum(f.Area for f in out) - shape.Area) > 1e-3 * shape.Area:
            return None
        return Part.makeCompound(out)
    except Exception as err:
        App.Console.PrintLog("FreeCAD meshsafe.joined: %s\n" % err)
        return None


def mesh(shape, linear, angular, segments=False, name=""):
    """The triangles of shape. linear in mm, angular in radians (OpenCASCADE's deflections). name: for the warning."""
    out, _linear, _angular, faults = _best(shape, linear, angular, segments)
    if faults[0]:
        out, faults = _closed_up(shape, linear, angular, segments, (out, faults))
    if faults[1] >= FAR:
        App.Console.PrintWarning("%s: some faces could not be cut into triangles. Check the file, or try another "
                                 "resolution.\n" % (name or "A body"))
    elif faults[0]:
        App.Console.PrintWarning("%s: its triangles leave a gap. Check the file, or try another resolution.\n"
                                 % (name or "A body"))
    return out


def view_settings(shape, view):
    """The (Deviation, Angular Deflection) that view, a temporary object's, needs so that the triangles it draws for
    shape miss nothing. None when its own settings do."""
    box = shape.BoundBox
    unit = (box.XLength + box.YLength + box.ZLength) / 300.0       # FreeCAD: deflection = sizes / 300 x Deviation
    angle = view.AngularDeflection
    linear, angular = unit * view.Deviation, math.radians(float(getattr(angle, "Value", angle)))
    if linear <= 0 or angular <= 0:
        return None
    _mesh, fine, close, _left = _best(shape.copy(True, False), linear, angular)
    return None if (fine, close) == (linear, angular) else (max(0.01, fine / unit), math.degrees(close))
