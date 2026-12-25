# SPDX-License-Identifier: LGPL-2.1-or-later
"""The picks later features made on a step that an edit takes away.

A hole of the Hole Wizard can have steps of its own after it: its Cosmetic Threads and its countersinks (Hole Options).
The user sees one feature, so a sketch, a fillet or another hole made on the part after it is picked on the last of those
steps. When the thread or the countersinks are switched off, the step is deleted. FreeCAD empties the links to it then:
a sketch came loose from its face, an Advanced Hole cut nothing any more, both without a message. The picks go to the
feature before the step instead, onto the same face, edge or point of the part (the links are written by swaplinks.py).
"""
import Part

from . import swaplinks

NEAR = 1e-5         # mm


def _inside(face):
    """A point in the face, off its edges where it can be."""
    u0, u1, v0, v1 = face.ParameterRange
    for part in (2, 3, 5, 9, 17):
        for i in range(1, part):
            for j in range(1, part):
                u, v = u0 + (u1 - u0) * i / part, v0 + (v1 - v0) * j / part
                if face.isPartOfDomain(u, v):
                    return face.valueAt(u, v)
    return face.Vertexes[0].Point if face.Vertexes else face.CenterOfMass


def _middle(edge):
    return edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)


def _normal(face, point):
    return face.normalAt(*face.Surface.parameter(point))


def same_place(shape, name, other):
    """The name in other of the face, edge or vertex that the one called name in shape lies on; None when it is gone."""
    kind = name.rstrip("0123456789")
    if kind not in ("Face", "Edge", "Vertex"):
        return None
    try:
        old = shape.getElement(name)
    except Exception:
        return None
    if kind == "Face":
        point, form = _inside(old), type(old.Surface)
        way = _normal(old, point)
    elif kind == "Edge":
        point, form = _middle(old), type(old.Curve)
    else:
        point = old.Point
    at = Part.Vertex(point)

    def fits(new):
        if kind == "Vertex":
            return new.Point.distanceToPoint(point) < NEAR
        if type(new.Surface if kind == "Face" else new.Curve) is not form:
            return False
        box = new.BoundBox
        box.enlarge(box.DiagonalLength * 0.1 + NEAR)       # (of the drawn triangles, which can end short of it)
        if not box.isInside(point) or new.distToShape(at)[0] > NEAR:
            return False
        return kind == "Edge" or _normal(new, point).dot(way) > 0.999

    news = {"Face": other.Faces, "Edge": other.Edges, "Vertex": other.Vertexes}[kind]
    number = int(name[len(kind):]) - 1
    order = ([number] if number < len(news) else []) + [i for i in range(len(news)) if i != number]
    return next(("%s%d" % (kind, i + 1) for i in order if fits(news[i])), None)


class _Places(swaplinks.Twins):
    """Faces, edges and points that are in the same place, whatever else changed about them."""

    def find(self, name):
        return same_place(self.old, name, self.new)


class Picks:
    """The picks on step, read while it is in the body (see swaplinks.built_on). leave: features that keep theirs."""

    def __init__(self, step, leave=()):
        built = swaplinks.built_on(step)
        self.step, self.shape, self.found = step, built[3], []
        for picks in built[2].values():
            for prop, value in list(picks.values.items()):
                # a plain link, as a pattern's to what it copies, isn't a pick: the step goes out of it
                if not any(sub for owner, subs in swaplinks._pairs(value) for sub in subs
                           if swaplinks._holder(owner, sub) == step):
                    del picks.values[prop]
            if picks.obj not in leave and (picks.values or picks.outside):
                self.found.append(picks)

    def give(self, to):
        """They go to the feature to. Call it when step is out of the body and still in the document. A pick whose face
        or edge goes with the step is written as a lost one, and its feature says so."""
        if self.found:
            moves = {self.step.Name: _Places(to, self.shape, to.Shape)}
            for picks in self.found:
                picks.hand_over(self.step, moves)
