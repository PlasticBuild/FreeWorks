# SPDX-License-Identifier: LGPL-2.1-or-later
"""What is built on an extrude stays on it when Thin Feature or Cap ends is switched on or off.

A thin extrude with Cap ends is two steps: the outer solid and a hidden cut that hollows it. The user sees one feature, so a
sketch or a fillet made after it is picked on the cut. Without the caps the cut is deleted, and FreeCAD empties the links to
it: a sketch came loose from its face without a message, and stayed behind at the next change of the depth. The end faces
become rings, or full again, and have another name then: what stood on them was marked as lost.

The picks are read before the change and go to the face or edge in the same place after it (see swaplinks.py). One that is
gone, as the wall's inner face when the caps close it, is marked as lost.
"""
import Part

from . import swaplinks


class _Places(swaplinks.Twins):
    """An end face with another outline is found by what the two have in common."""

    def __init__(self, owner, old, new):
        super().__init__(owner, old, new, changed=True)

    def find(self, name):
        return super().find(name) or (self._flat(name) if name.startswith("Face") else None)

    def _flat(self, name):
        old = self.old.getElement(name)
        if not isinstance(old.Surface, Part.Plane):
            return None
        way, at, best = old.normalAt(0, 0), old.Vertexes[0].Point, (self.near, None)
        for k, face in enumerate(self.new.Faces, 1):
            if (isinstance(face.Surface, Part.Plane) and face.normalAt(0, 0).dot(way) > 1 - 1e-9
                    and abs((face.Vertexes[0].Point - at).dot(way)) < self.near):
                shared = old.common(face).Area
                if shared > best[0]:
                    best = shared, "Face%d" % k
        return best[1]


class Kept:
    """The picks on feature and on what follows it, read before the change."""

    def __init__(self, feature, step=None):
        self.feature, self.last = feature, step or feature
        self.after, self.later, self.picks, shape = swaplinks.built_on(feature)
        self.shapes = {feature.Name: shape}
        if step is not None:            # the hidden cut and its profile
            self.shapes[step.Name] = step.Shape
            for obj in (step, step.Profile[0]):
                self.picks.pop(obj.Name, None)
                self.later.pop(obj.Name, None)
            self.after = [obj for obj in self.after if obj.Name in self.later or obj.Name in self.picks]

    def give(self, to):
        """to, the feature or its hidden cut, whichever is the last step now, has its new shape."""
        if not self.picks:
            return
        feature, later = self.feature, self.later
        rebuild = {name for p in self.picks.values() for name in p.owners if name in later}
        for name in list(rebuild):
            rebuild.update(o.Name for o in later[name].OutListRecursive if o.Name in later)
        order, before = swaplinks._in_order(self.after), {name: later[name].Shape for name in rebuild}
        moves = {name: _Places(to, shape, to.Shape) for name, shape in self.shapes.items()}
        for obj in order:
            if obj.Name in self.picks:
                self.picks[obj.Name].hand_over(self.last, moves)
            if obj.Name in rebuild:
                obj.recompute()
                moves[obj.Name] = _Places(obj, before[obj.Name], obj.Shape)
        from . import persistrefs
        persistrefs.learn(feature.Document)
        self.picks = {}


def switched(feature, helper, step, values, allowed):
    """Kept, when these new values switch Thin Feature or Cap ends; else None."""
    thin, caps = helper is not None and bool(helper.Thin), step is not None
    will_thin = bool(values.get("Thin", thin))
    will_caps = will_thin and allowed and bool(values.get("CapEnds", getattr(helper, "CapEnds", False)))
    if (thin, caps) == (will_thin, will_caps) or feature.Shape.isNull():
        return None
    return Kept(feature, step)
