# SPDX-License-Identifier: LGPL-2.1-or-later
"""A sketch keeps its corners when a boss or cut is built on it.

Where two arcs of an outline nearly touch along their way to their common corner, they cross just before it. When FreeCAD
builds a boss or cut on such an outline it ends both arcs at that crossing. That is right, but it does so in the sketch's
own edges and leaves the sketch's corner where it was, a millimetre or more past them. The first boss is right. The next
time that a feature is built on the sketch as it is now, its corner gets a tolerance as wide as that gap, and OpenCascade
joins such a boss to the part wrongly: another volume, reported as valid. FreeWorks builds some features twice (up to
their faces, with a draft, with another tolerance), so that happened within one rebuild.

Right after a feature was built, before anything builds it again, its sketch is looked at, and before the first rebuild of
an opened file every sketch that a feature uses. One whose corner lies beside its edges is calculated again, by itself:
that makes its edges anew, with all their names. (A shape given to a sketch from outside loses the second name of each
corner, and later picks with it.) Switch (Mod/FreeWorks): SketchCorners.
"""
import FreeCAD as App

FAR = 1e-6          # mm, from a corner to the end of its edge
_seen = set()
_checked = {}       # document -> names of the sketches that were looked at
_busy = set()
_observers = []


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level)."""
    if site not in _seen:
        _seen.add(site)
        App.Console.PrintLog("FreeCAD sketchcorners %s: %s\n" % (site, err))


def on():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("SketchCorners", True)


def loose(shape):
    """Whether a corner lies beside the end of its edge. FreeCAD calls such an outline invalid, which it tells quickly."""
    if shape.isNull() or shape.isValid():
        return False
    for edge in shape.Edges:
        if edge.Vertexes:
            first, last = edge.ParameterRange
            for end, corner in (edge.valueAt(first), edge.firstVertex()), (edge.valueAt(last), edge.lastVertex()):
                if end.distanceToPoint(corner.Point) > max(FAR, 2.0 * corner.Tolerance):
                    return True
    return False


def sketches_of(obj):
    """The sketches that obj is built on: its profile and, for a loft or sweep, the other sections."""
    found = []
    for link in [getattr(obj, "Profile", None)] + list(getattr(obj, "Sections", None) or []):
        sketch = link[0] if isinstance(link, tuple) and link else link
        if getattr(sketch, "TypeId", "").startswith("Sketcher::SketchObject") and sketch not in found:
            found.append(sketch)
    return found


def renew(sketch):
    """Calculates a sketch with a loose corner again. True when it had one."""
    key = sketch.Document.Name, sketch.Name
    if key in _busy or not loose(sketch.Shape):
        return False
    _busy.add(key)
    try:
        was = "Touched" in sketch.State
        sketch.recompute()
        if not was:
            sketch.purgeTouched()
    finally:
        _busy.discard(key)
    App.Console.PrintLog("FreeCAD: %s: a corner lay beside its edges, calculated again\n" % sketch.Label)
    return True


class _Watch:
    def slotBeforeRecomputeDocument(self, doc):
        try:
            if not on():
                return
            known = _checked.setdefault(doc.Name, set())
            for obj in doc.Objects:
                # A feature that failed or was undone tells nobody that it was built, so those are always looked at.
                again = "Touched" in obj.State or "Invalid" in obj.State
                for sketch in sketches_of(obj):
                    if sketch.Document is doc and (again or sketch.Name not in known):
                        known.add(sketch.Name)
                        renew(sketch)
        except Exception as err:
            _fw_log("before", err)

    def slotRecomputedObject(self, obj):
        try:
            sketches = sketches_of(obj)
            if sketches and on():
                for sketch in sketches:
                    renew(sketch)
        except Exception as err:
            _fw_log("recomputed", err)

    def slotDeletedDocument(self, doc):
        _checked.pop(doc.Name, None)


def install():
    if not _observers:
        _observers.append(_Watch())
        App.addDocumentObserver(_observers[0])
