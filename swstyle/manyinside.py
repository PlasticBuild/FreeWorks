# SPDX-License-Identifier: LGPL-2.1-or-later
"""Which of many points lie in a solid. Shape.isInside looks at the whole solid again for every point (1 to 16 ms), and the check of
a Shell asks for hundreds at every rebuild: two thirds of its time.

Here the solid's faces are meshed once, and a straight line from each point is followed through the mesh. A point near a face, and one
for which two such lines in different directions don't agree, is still asked of FreeCAD, so the answers are the same. Switch ManyInside."""
import time

import FreeCAD as App

WORTH = 0.15            # seconds: a mesh isn't worth it when FreeCAD needs less for all the points
NEAR = 2.5              # times fine: nearer to a face than this the mesh isn't asked
MOST = 60000            # triangles
LOOSE = 15              # times fine: with a corner looser than this the mesh isn't asked
_WAYS = App.Rotation(App.Vector(1, 0.31, 0.17), 37.3), App.Rotation(App.Vector(0.23, 1, -0.41), 71.9)   # square to no usual face


def enabled():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("ManyInside", True)


class Many:
    """isInside of solid, after look(points) without asking FreeCAD for most of them. fine: how far the mesh may be from the
    faces, in mm."""

    def __init__(self, solid, fine):
        self.solid, self.fine, self.known, self.mesh = solid, fine, {}, None

    def isInside(self, point, tolerance, on_face):
        known = self.known.get((point.x, point.y, point.z))
        return self.solid.isInside(point, tolerance, on_face) if known is None else known

    def look(self, points):
        if len(points) < 30 or not enabled():
            return
        if self.mesh is None:
            began = time.perf_counter()
            for p in points[::len(points) // 4][:4]:
                self.solid.isInside(p, 1e-7, True)
            if (time.perf_counter() - began) / 4 * len(points) < WORTH:
                return
        import numpy as np
        if self.mesh is None:
            try:
                self.mesh = _mesh(self.solid, self.fine, np)
            except Exception:
                self.mesh = ()          # then FreeCAD is asked for every point, as before
        if not self.mesh:
            return
        at = np.array([tuple(p) for p in points])
        first, second = (_crossed(at @ turn, corners, NEAR * self.fine, np) for turn, corners in self.mesh)
        sure = (first == second) & ((first == 0) | (first == 1))
        self.known.update((tuple(p), bool(n)) for p, n, ok in zip(at.tolist(), first.tolist(), sure.tolist()) if ok)


def _mesh(solid, fine, np):
    """[(turn, corners of the triangles turned that way)], or () when it isn't to be trusted."""
    if solid.getTolerance(1) > LOOSE * fine:        # FreeCAD's own answers are by chance there, and the check of a Shell refuses it by them
        return ()
    import MeshPart             # (Shape.tessellate takes a finer angle the finer the mesh is: a hundred times the triangles)
    copy = solid.copy()         # the mesh stays on the shape it is made for, and changes its BoundBox
    mesh = MeshPart.meshFromShape(Shape=copy, LinearDeflection=fine, AngularDeflection=0.5, Relative=False)
    points, triangles = mesh.Topology
    if not triangles or len(triangles) > MOST or not mesh.isSolid():        # (a face without triangles: a line gets out there)
        return ()
    if abs(mesh.Volume - solid.Volume) > fine * solid.Area:
        return ()
    points, triangles = np.array([tuple(p) for p in points]), np.array(triangles)
    out = []
    for way in _WAYS:
        turn = np.array([tuple(way.multVec(App.Vector(*axis))) for axis in ((1, 0, 0), (0, 1, 0), (0, 0, 1))]).T
        out.append((turn, (points @ turn)[triangles]))
    return out


def _crossed(at, corners, near, np):
    """For each point how often a line up from it leaves the solid less how often it enters: 1 inside, 0 outside. -99: near a face."""
    low, high = corners.min(axis=1), corners.max(axis=1)
    count = np.zeros(len(at), int)
    a, ab, ac = corners[:, 0], corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]
    normal = np.cross(ab, ac)
    size = np.linalg.norm(normal, axis=1)
    for begin in range(0, len(at), 256):
        some = at[begin:begin + 256]
        x, y, z = (some[:, k, None] for k in range(3))
        over = (x >= low[:, 0] - near) & (x <= high[:, 0] + near) & (y >= low[:, 1] - near) & (y <= high[:, 1] + near) \
            & (z <= high[:, 2] + near)
        i, k = over.nonzero()
        p, n = some[i] - a[k], normal[k]
        up = (p * n).sum(axis=1)                    # > 0: on the outer side
        close = (np.abs(up) <= near * size[k]) & (some[i, 2] >= low[k, 2] - near)
        with np.errstate(divide="ignore", invalid="ignore"):
            u = (p[:, 0] * ac[k, 1] - p[:, 1] * ac[k, 0]) / n[:, 2]
            v = (ab[k, 0] * p[:, 1] - ab[k, 1] * p[:, 0]) / n[:, 2]
            hit = (u >= 0) & (v >= 0) & (u + v <= 1) & (up * n[:, 2] < 0)       # the triangle lies above the point
        np.add.at(count, begin + i[hit], np.sign(n[hit, 2]).astype(int))
        count[begin + i[close]] = -99
    return count
