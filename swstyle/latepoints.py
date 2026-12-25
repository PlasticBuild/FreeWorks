# SPDX-License-Identifier: LGPL-2.1-or-later
"""A position added in the sketch of a hole that goes Up To Next, Up To Surface or an offset from it.

FreeCAD's Hole has one depth for all its positions. The Hole Wizard page gives a hole with several of them a hidden Hole
Options step, where each position ends at its own depth. A hole made with one position has no such step: a second
position, put in by Edit Sketch, then went as deep as the deepest one, and nothing said so. Nor did the step that one
has for its countersinks tell them apart. Here the hole gets the step, or its step the ends, from the change itself, in
the same Undo step. A hole that had more positions and no such step keeps its shape.
"""

import FreeCAD as App

from . import holeends, holeoptions, holespec, userstep

_HAD = {}                       # (document, hole) names -> positions before the change under way
_PAIRS = set()                  # (document, hole) names that got the step here: one of the two is on the screen


def _log(error):
    App.Console.PrintLog("FreeCAD: hole positions: %s\n" % error)


def _holes_on(sketch):
    for obj in sketch.InList:
        if (obj.TypeId == "PartDesign::Hole" and getattr(obj, "HoleEnd", "") in holeends.OWN_ENDS
                and obj.Profile and obj.Profile[0] is sketch):
            yield obj


def _ends_together(hole):
    """True when all positions of the hole end at one depth: it has no Hole Options step, or one for countersinks only."""
    step = holeoptions.existing(hole)
    return step is None or not getattr(step, "OwnEnds", True)


def _in_edit(sketch):
    if not App.GuiUp:
        return False
    import FreeCADGui as Gui
    doc = Gui.getDocument(sketch.Document.Name)
    view = doc.getInEdit() if doc is not None else None
    return view is not None and view == sketch.ViewObject


def _work(doc, items):
    for name in items:
        had = _HAD.pop((doc.Name, name), None)
        hole = doc.getObject(name)
        if (had is None or had > 1 or hole is None or hole.TypeId != "PartDesign::Hole"
                or not _ends_together(hole) or not holeoptions.wants_own_ends(hole)):
            continue
        step, spec = holeoptions.existing(hole), holespec.stored(hole)
        if step is not None:
            step.OwnEnds = True
        elif not spec or holeoptions.sync(hole, spec) is None:
            continue
        _PAIRS.add((doc.Name, name))
        if _in_edit(hole.Profile[0]):
            holeoptions.existing(hole).ViewObject.Visibility = False    # the sketch is open: nothing over it
        else:
            holeends.follow_up(doc)


_FOLLOW = userstep.Follow(_work)


def _one_shown():
    """The hole and its step are one feature to the user: the later one is on the screen."""
    for key in list(_PAIRS):
        doc = App.listDocuments().get(key[0])
        if doc is None:
            _PAIRS.discard(key)
            continue
        hole = doc.getObject(key[1])
        if hole is None or hole.ViewObject is None or _in_edit(hole.Profile[0] if hole.Profile else hole):
            continue
        body = hole.getParentGeoFeatureGroup()
        step = holeoptions.existing(hole)
        last = step if step is not None else hole
        if body is None:
            continue
        if body.Tip is last and not last.ViewObject.Visibility and not any(
                o is not hole and o.ViewObject is not None and o.ViewObject.Visibility and o.isDerivedFrom("PartDesign::Feature")
                for o in body.Group):
            last.ViewObject.Visibility = True
        if step is not None and hole.ViewObject.Visibility:
            hole.ViewObject.Visibility = False


def _soon():
    if _PAIRS and App.GuiUp:
        from PySide import QtCore
        QtCore.QTimer.singleShot(0, lambda: holeends._guarded(_one_shown))


class _Positions:
    def slotBeforeChangeObject(self, obj, prop):
        if prop != "Geometry" or obj.TypeId != "Sketcher::SketchObject" or obj.Document.Restoring or obj.Document.Transacting:
            return
        try:
            for hole in _holes_on(obj):
                if _ends_together(hole):
                    _HAD.setdefault((obj.Document.Name, hole.Name), len(holeoptions._points(hole)[0]))
                    _FOLLOW.add(obj.Document, hole.Name)
                    if not _FOLLOW.waits(obj.Document, hole.Name):
                        _HAD.pop((obj.Document.Name, hole.Name), None)
        except Exception as error:
            _log(error)

    def slotAbortTransaction(self, doc):
        for key in [k for k in _HAD if k[0] == doc.Name]:
            del _HAD[key]

    def slotUndoDocument(self, doc):
        _soon()

    slotRedoDocument = slotUndoDocument


class _Leaving:
    def slotResetEdit(self, view):
        _soon()


_WATCH = []


def watch():
    if _WATCH:
        return
    _WATCH.append(_Positions())
    App.addDocumentObserver(_WATCH[0])
    if App.GuiUp:
        import FreeCADGui as Gui
        _WATCH.append(_Leaving())
        Gui.addDocumentObserver(_WATCH[1])
