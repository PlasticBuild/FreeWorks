# SPDX-License-Identifier: LGPL-2.1-or-later
"""Picks on a part that is edited inside an assembly. The assembly is in front, the feature goes into the part's own
file. FreeCAD names the picked face as the part's own, but gives the clicked point where the assembly shows it."""

import FreeCAD as App

try:
    import FreeCADGui as Gui
except ImportError:
    Gui = None


class Pick:
    """One picked object, with the points where it stands in its own file."""

    def __init__(self, entry, points):
        self.Object, self.SubElementNames, self.PickedPoints = entry.Object, entry.SubElementNames, points


def part():
    """The body edited inside the assembly in front, or None."""
    try:
        from . import asmincontext
        found = asmincontext._context()
    except Exception as error:
        App.Console.PrintLog("FreeCAD contextpick.py: %s\n" % error)
        return None
    if not found or found[0].Document != App.ActiveDocument or found[2].Document == App.ActiveDocument:
        return None
    return found[2]


def in_front(doc):
    """True when doc is worked on: it is in front, or its part is edited inside the assembly in front."""
    if doc == App.ActiveDocument:
        return True
    body = part()
    return body is not None and body.Document == doc


def own(top, path):
    """The object in the edited part's file that a path picked in the assembly ends at, or None."""
    body = part()
    if body is None or len(path) < 2:
        return None
    found = top.getSubObject(".".join(path[:-1]) + ".", 1)
    return found if found is not None and found.Document == body.Document else None


def picks():
    """The selection as FreeCAD gives it; while a part is edited in an assembly, what was picked on that part."""
    found = Gui.Selection.getSelectionEx()
    body = part()
    if body is None:
        return found
    paths = Gui.Selection.getSelectionEx("", 0)
    return [Pick(entry, [_in_file(paths, entry.Object, entry.SubElementNames, p) for p in entry.PickedPoints])
            for entry in found if entry.Object.Document == body.Document]


def point_in_file(doc, name, sub, point):
    """A clicked point as the page of a feature in the document doc needs it."""
    body = part()
    if point is None or body is None or body.Document.Name != doc:
        return point
    obj = body.Document.getObject(name)
    if obj is None:
        return point
    at = _in_file(Gui.Selection.getSelectionEx("", 0), obj, [sub.rpartition(".")[2]], App.Vector(*point))
    return (at.x, at.y, at.z)


def _in_file(paths, obj, elements, point):
    """A point clicked in the assembly, where it is in the file of the picked object obj. The same part can stand in
    the assembly more than once: the component that has obj at the point counts."""
    from . import holespec
    best = None
    for top in paths:
        for sub in top.SubElementNames:
            path, _dot, element = sub.rpartition(".")
            if element not in elements or not path or top.Object.getSubObject(path + ".", 1) != obj:
                continue
            stands = App.Placement(top.Object.getSubObject(path + ".", 3))
            shown = top.Object.getSubObject(sub)
            off = shown.distToShape(_vertex(point))[0] if element else 0.0
            if best is None or off < best[0]:
                best = off, holespec._plane(obj).multiply(stands.inverse()).multVec(point)
    return App.Vector(point) if best is None else best[1]


def _vertex(point):
    import Part
    return Part.Vertex(point)
