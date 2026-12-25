# SPDX-License-Identifier: LGPL-2.1-or-later
"""Whether a boss or cut came out right, told by rays through meshes.

FreeCAD's own tests (is this point inside, how large is the volume) go wrong on a broken solid, such as a modelled thread
after some cuts. A mesh of it is still good. Rays go through the meshes of the part before, of the boss or cut and of the
result; along each ray the result has to be the part before with the boss added, or with the cut taken away.
"""
import FreeCAD as App

LOOK = App.Rotation(App.Vector(0.31, 0.87, 0.38), 37.3)     # askew, so that no ray runs along a face
NEAR, WIDE = 28, 22                     # rays each way: across the boss or cut, and across the whole part
GOOD, BAD = 0.02, 0.1                   # what may be wrong, as a part of what the feature changes; from where on it is wrong
MAX_FACES = 4000
FINENESS = 1.0, 1.7, 0.6, 2.7            # of the meshes that are asked, one after the other
ENDLESS = 50.0                          # a face this many times as large as the outside of its box (a right one: below 1)
HOLES = 1.0, 1.0, 1.0                   # faces of the result are missing: all of it is wrong


def _endless(shape):
    """A face is far larger than the space it stands in: a broken fillet. FreeCAD's mesh of it never ends."""
    for face in shape.Faces:
        box = face.BoundBox
        x, y, z = box.XLength, box.YLength, box.ZLength
        if not face.Area <= ENDLESS * 2 * (x * y + y * z + x * z) + 1e-6:
            return True
    return False


def _triangles(solid, fine):
    import numpy as np
    points, faces = solid.tessellate(fine)
    if not faces:
        return None
    p = np.array([(v.x, v.y, v.z) for v in points])
    a, b, c = (p[[f[i] for f in faces]] for i in range(3))
    size = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (c[:, 0] - a[:, 0]) * (b[:, 1] - a[:, 1])
    keep = abs(size) > 1e-12
    a, b, c, size = a[keep], b[keep], c[keep], size[keep]
    corners = np.stack((a[:, :2], b[:, :2], c[:, :2]))
    return a, b, c, size, corners.min(0), corners.max(0)


def _slice(meshes, x):
    """[(the triangles of a solid that rays at x can meet, from which y, to which y)], without the solids they all miss."""
    out = []
    for mesh in meshes:
        keep = (mesh[4][:, 0] <= x) & (mesh[5][:, 0] >= x)
        if keep.any():
            part = tuple(row[keep] for row in mesh)
            out.append((part, part[4][:, 1].min(), part[5][:, 1].max()))
    return out


def _beside(meshes, box):
    """The meshes, each with only the triangles that upright rays through the box can meet."""
    out = []
    for mesh in meshes:
        low, high = mesh[4:]
        keep = (low[:, 0] <= box.XMax) & (high[:, 0] >= box.XMin) & (low[:, 1] <= box.YMax) & (high[:, 1] >= box.YMin)
        if keep.any():
            out.append(tuple(row[keep] for row in mesh))
    return out


def _crossings(mesh, x, y):
    """Where the upright ray at x, y goes through the mesh, from below."""
    import numpy as np
    a, b, c, size, low, high = mesh
    k = np.nonzero((low[:, 1] <= y) & (high[:, 1] >= y))[0]
    a, b, c, size = a[k], b[k], c[k], size[k]
    u = ((x - a[:, 0]) * (c[:, 1] - a[:, 1]) - (c[:, 0] - a[:, 0]) * (y - a[:, 1])) / size
    v = ((b[:, 0] - a[:, 0]) * (y - a[:, 1]) - (x - a[:, 0]) * (b[:, 1] - a[:, 1])) / size
    on = (u >= 0) & (v >= 0) & (u + v <= 1)
    return np.sort(a[on, 2] + u[on] * (b[on, 2] - a[on, 2]) + v[on] * (c[on, 2] - a[on, 2]))


def _along(meshes, x, y):
    """The crossings with each solid, or None: a hole in a mesh, or the edge of a triangle."""
    rows = [_crossings(m, x, y) for m, low, high in meshes if low <= y <= high]
    return None if any(len(r) % 2 for r in rows) else rows


def _within(rows, at):
    import numpy as np
    out = np.zeros(len(at), bool)
    for row in rows:
        out |= np.searchsorted(row, at) % 2 == 1
    return out


def _grid(box, n):
    """The places of n x n rays across a box, and the area that each one stands for."""
    w, h = box.XLength / n, box.YLength / n
    return [box.XMin + w * (i + 0.5137) for i in range(n)], [box.YMin + h * (i + 0.4871) for i in range(n)], w * h


def _wrong(before, tool, after, adds, grid, short):
    """(what is wrong, what the boss or cut has to change, the volume of the part before). None when too many rays say nothing:
    a mesh has holes, or the change is very thin. When it is the result's only, faces of it are missing: that is wrong."""
    import numpy as np
    wrong = size = change = seen = part = 0.0
    silent, holes = 0, 0
    xs, ys, area = grid
    for x in xs:
        near = [_slice(m, x) for m in (before, tool, after)]
        for y in ys:
            rows = [_along(m, x, y) for m in near]
            if None in rows[:2]:
                silent += 1
                continue
            if rows[2] is None:
                holes += 1
                continue
            ends = np.sort(np.concatenate([np.zeros(0)] + [c for r in rows for c in r]))
            if len(ends) < 2:
                continue
            length, at = np.diff(ends), (ends[1:] + ends[:-1]) / 2
            was, tools, now = (_within(r, at) for r in rows)
            want = was | tools if adds else was & ~tools
            wrong += length[(want != now) & (length > short)].sum()     # (shorter: a mesh follows its faces only so closely)
            size += length[tools].sum()
            change += length[want != was].sum()
            seen += length[(want != was) & (length > short)].sum()
            part += length[was].sum()
    few = len(xs) * len(ys) // 10
    size *= 0.05
    if silent > few or change > GOOD * size and seen < 0.5 * change:    # (most of what it changes is thinner than the rays can tell)
        return None
    return HOLES if holes > few else (wrong * area, max(change, size) * area, part * area)


def says(before, tool, after, adds, room=None):
    """True when the result is right, False when it is wrong, None when the rays cannot tell. room: a shape to look all over, when
    tool may be only a bit of what the feature changes, or a list of them: each one has to be right by itself (one wrong copy
    of many is a small part of what they all change)."""
    try:
        if not after.Solids or not tool.Solids or len(after.Faces) + len(before.Faces) > MAX_FACES:
            return None
        if _endless(before) or _endless(tool):
            return None
        if _endless(after):
            return False
        fine = min(max(tool.BoundBox.DiagonalLength / 400.0, 0.01), 0.05)
        said = []
        for part in FINENESS:           # a right solid can get a bad mesh, now and then: two that are whole must agree
            found = _measured(before, tool, after, adds, part * fine, room or tool)
            grade = _grade(found)
            if grade:
                return True
            if HOLES not in found:
                said.append(grade)
                if len(said) == 2:
                    break
        return False if not any(grade is None for grade in said) else None
    except Exception as err:
        App.Console.PrintLog("FreeCAD raywitness: %s\n" % err)
        return None


def _grade(found):
    if found[-1] is None or found[-1][2] <= 0.0 or all(row is None or row[1] <= 0.0 for row in found[:-1]):
        return None
    far, _change, part = found[-1]
    clear = [row for row in found[:-1] if row is not None and row[1] > 0.0]
    if far > BAD * part or any(wrong > BAD * change for wrong, change, _part in clear):
        return False
    return True if len(clear) == len(found) - 1 and far < GOOD * part and \
        all(wrong < GOOD * change for wrong, change, _part in clear) else None


def _measured(before, tool, after, adds, fine, room):
    """[_wrong across the boss or cut (room, or each of several), and across the whole part]."""
    turned, turn = [], App.Placement(App.Vector(), LOOK)
    for shape in (before, tool, after, *(room if isinstance(room, (list, tuple)) else [room])):
        shape = shape.copy()            # (not the shape on the screen: it would keep these triangles)
        shape.Placement = turn.multiply(shape.Placement)
        turned.append(shape)
    meshes = [[m for m in (_triangles(s, fine) for s in shape.Solids) if m is not None] for shape in turned[:3]]
    whole = turned[0].BoundBox
    near = [shape.BoundBox for shape in turned[3:]]
    for box in near:
        whole.add(box)
    return [_wrong(*[_beside(m, box) for m in meshes], adds, _grid(box, n), 6 * fine) for box, n in [(box, NEAR) for box in near] + [(whole, WIDE)]]
