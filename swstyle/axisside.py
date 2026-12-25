# SPDX-License-Identifier: LGPL-2.1-or-later
"""A revolve needs its whole profile on one side of the axis.

FreeCAD refuses a sketch that crosses the axis, but looks only at axes that lie in the sketch's plane. With an edge or an
axis beside that plane it builds a solid that runs through itself: a wrong volume, often a negative one, and mostly no
message at all. Seen square to the sketch the rule is the same for every axis: a profile that lies on both sides of the
axis' line on the sketch plane passes itself on the way round.

Such a feature gets the red mark and a What's Wrong row, and its page says so instead of closing with OK. An axis beside
the plane with the whole profile on one side comes out right and is left alone.
"""
import FreeCAD as App

_SEEN = set()
TYPES = ("PartDesign::Revolution", "PartDesign::Groove")
MARK = "FwWrongAxis"            # on a revolve about such an axis: the reason, saved with the file
WORDS = "The profile lies on both sides of the axis of revolution: pick another axis, or keep the profile on one side of it."
NEAR = 1e-4                     # mm a profile may reach over the axis: drawn on it, only not exactly


def _fw_log(site, err):
    if site not in _SEEN:
        _SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def _wires(obj):
    link = obj.Profile
    if not link or link[0] is None:
        return []
    shape = link[0].Shape
    faces = [shape.getElement(sub) for sub in link[1] if sub.startswith("Face")]
    return [wire for part in (faces or [shape]) for wire in part.Wires]


def _points(edge):
    if edge.Curve.TypeId == "Part::GeomLine":
        return [v.Point for v in edge.Vertexes]
    return edge.discretize(100)


def crossed(obj):
    """True when the profile lies on both sides of the axis obj was last built about."""
    # copies: a vector read from a property writes back into it when changed, and normalize() changes it
    base, axis = App.Vector(obj.Base), App.Vector(obj.Axis)
    if axis.Length < 1e-9:
        return False
    for wire in _wires(obj):
        plane = wire.findPlane()
        if plane is None:
            continue
        across = axis.normalize().cross(plane.Axis)
        if across.Length < 1e-6:
            continue            # square to the sketch: there is no solid, FreeCAD says so itself
        across.normalize()
        sides = [(point - base).dot(across) for edge in wire.Edges for point in _points(edge)]
        if sides and min(sides) < -NEAR and max(sides) > NEAR:
            return True
    return False


def text(obj):
    """Why this revolve is wrong, "" when it is not. A feature FreeCAD refused has FreeCAD's own words."""
    words = getattr(obj, MARK, "")
    return words if words and "Invalid" not in obj.State else ""


def refusal(obj):
    """What the page says instead of OK, None when the axis is all right."""
    try:
        return WORDS if crossed(obj) else None
    except Exception as err:
        _fw_log("axisside.py:refusal", err)
        return None


def mark(obj):
    words = WORDS if crossed(obj) else ""
    if words == getattr(obj, MARK, ""):
        return
    waiting = "Touched" in obj.State
    if MARK not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", MARK, "Part Design", "Why the axis does not fit", 0, False, True)
    setattr(obj, MARK, words)
    if not waiting:
        obj.purgeTouched()
    if words:
        App.Console.PrintWarning("FreeCAD: %s: %s\n" % (obj.Label, words))


def look_at(doc):
    """The revolves of a part as it was opened: older versions saved wrong ones without a word."""
    for obj in doc.Objects:
        if obj.TypeId in TYPES and obj.isValid():
            try:
                mark(obj)
            except Exception as err:
                _fw_log("axisside.py:opened", err)


class _Watch:
    def slotRecomputedObject(self, obj):
        try:
            if obj.TypeId in TYPES and obj.isValid():
                mark(obj)
        except Exception as err:
            _fw_log("axisside.py:recomputed", err)


_watch = []


def install():
    if not _watch:
        _watch.append(_Watch())
        App.addDocumentObserver(_watch[0])
        if App.GuiUp:
            from . import restorehook
            restorehook.on_restored(look_at)
