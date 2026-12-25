# SPDX-License-Identifier: LGPL-2.1-or-later
"""Dimensions of a drawing stay on their edges when a change of the part is undone or done again.

A dimension names the edges and points it measures by their number in the view ("Vertex43"). After a change of the part the
numbers are others, and FreeCAD 26.3 looks for each edge again by the place it noted for it (SavedGeometry). That is right for a
change, but wrong for Undo: the views are worked out in the background, so most of the new numbers are given after the undo
step was closed and Undo does not bring the old ones back, or it brings them back and notes places from lines that are not
drawn again yet. Dimensions then showed 0, or the distance between two other points.

So each undo step keeps the numbers and the noted places from before and after it. Undo, Redo and Cancel give the numbers back
and take the places away, so FreeCAD does not look for them among the old lines. Each dimension gets its place back once its
line is drawn there again: without it, FreeCAD could not follow the next change of the part.

A second fault of FreeCAD 26.3, with no Undo in it: when the view gets fewer lines (a hole is deleted), a dimension whose
number is now past the last line is not looked for at all and shows 0, though its line is still there. find_again does
that. It is also what Undo needs in a drawing that has a file of its own: there it is one more change of the part.

In such a drawing a step can be older than the last change of the part, which Undo does not take back. The numbers and
places kept for it are then those of another part. But the part is the same before and after Undo: when the step broke or
turned a view, its dimensions go to the places on the part that they measured just before Undo (breakkeep.places)."""

import FreeCAD as App

from . import cosmeticsafe
from .cosmeticsafe import _fw_log, references

NOTED = ("References2D", "SavedGeometry", "BoxCorners")
TURNS = ("Rotation", "Breaks", "Gap")       # a view shows its part elsewhere on the sheet
LIMIT = 200         # steps kept for a document, more than FreeCAD keeps
NEAR = 1e-3         # mm


class _Step:
    def __init__(self, name, numbers):
        self.name, self.before, self.after = name, numbers, dict(numbers)
        self.turns = False              # it broke or turned a view

    def name_of(self, dimension, numbers):
        return numbers[dimension][0] if dimension in numbers else None


class _Steps:
    """The steps of one document: done, undone, whether the last one done is still open, and how many FreeCAD had then.
    waiting: what the dimensions had whose places are still to be given back; lent: those that have them for a save."""

    def __init__(self):
        self.done, self.undone, self.open, self.count = [], [], False, 0
        self.waiting, self.lent, self.looking, self.giving = {}, [], False, False
        self.places = None              # breakkeep.places before Undo, until the views are drawn


def _numbers_of(dimension):
    """(((view, "Edge4"), ...), places, corners) or None for a dimension that does not go by the numbers of a view's lines."""
    refs = references(dimension)
    if not refs or dimension.References3D or any(view is None for view, _name in refs):
        return None
    return tuple((view.Name, name) for view, name in refs), dimension.SavedGeometry, dimension.BoxCorners


def _numbers(doc):
    found = {d.Name: _numbers_of(d) for d in doc.findObjects("TechDraw::DrawViewDimension")}
    return {name: noted for name, noted in found.items() if noted}


def _views_change(doc):
    """Something the views show waits for a rebuild (not only a note or a dimension that was moved)."""
    return any("Touched" in o.State and (not o.isDerivedFrom("TechDraw::DrawView") or
                                         o.isDerivedFrom("TechDraw::DrawViewPart")) for o in doc.Objects)


def _line(view, name):
    """The view's line or point "Edge4" / "Vertex4", None when it has no such number (now)."""
    try:
        return view.getEdgeBySelection(name) if name.startswith("Edge") else view.getVertexBySelection(name)
    except Exception:
        return None


def _at(view, line, place):
    """The line lies at the noted place (kept unturned, with y downwards)."""
    want = [cosmeticsafe.shown(view, App.Vector(v.X, -v.Y, 0)) for v in place.Vertexes]
    return len(want) == len(line.Vertexes) and abs(line.Length - place.Length) < NEAR and all(
        (a - b.Point).Length < NEAR for a, b in zip(want, line.Vertexes))


def _drawn_there(dimension, places):
    """The view's lines with the dimension's numbers lie at the noted places."""
    refs = references(dimension)
    lines = [_line(view, name) for view, name in refs]
    return len(refs) == len(places) and None not in lines and all(
        _at(view, line, place) for (view, _name), line, place in zip(refs, lines, places))


def _name_at(view, kind, place):
    """The number of the view's line or point ("Edge" / "Vertex") at the noted place, or None."""
    count = 0
    while True:
        line = _line(view, "%s%d" % (kind, count))
        if line is None:                # past the last one
            return None
        if _at(view, line, place):
            return "%s%d" % (kind, count)
        count += 1


def find_again(doc):
    """Dimensions with a number past the view's last line go to the line at their noted place. How many did."""
    from . import drawcopyrefs
    found = 0
    for dimension in doc.findObjects("TechDraw::DrawViewDimension"):
        noted = _numbers_of(dimension)
        refs = references(dimension) if noted else ()
        if not noted or len(refs) != len(noted[1]) or any(
                not name.startswith(("Edge", "Vertex")) or _line(view, "Edge0") is None for view, name in refs) or all(
                _line(view, name) is not None for view, name in refs):
            continue
        names = [_name_at(view, name.rstrip("0123456789"), place) for (view, name), place in zip(refs, noted[1])]
        if None not in names:
            drawcopyrefs.moved_as_in_rebuild(dimension, [(view, name) for (view, _old), name in zip(refs, names)])
            dimension.recompute()
            dimension.purgeTouched()
            found += 1
    return found


def give_back(doc, numbers):
    """The numbers back to the dimensions, the noted places away. What still waits for its places."""
    now = _numbers(doc)
    if not numbers or (all(now.get(name, old)[0] == old[0] for name, old in numbers.items()) and not _views_change(doc)):
        return {}
    waiting = {}
    for name, noted in numbers.items():
        if name not in now:
            continue
        dimension, refs = doc.getObject(name), [(doc.getObject(view), line) for view, line in noted[0]]
        if any(view is None for view, _line in refs):
            continue
        if now[name][0] != noted[0]:
            dimension.References2D = refs
        dimension.SavedGeometry, dimension.BoxCorners = [], []
        waiting[name] = noted
    return waiting


def _set_places(dimension, places, corners):
    rebuilt = "Touched" not in dimension.State
    dimension.SavedGeometry, dimension.BoxCorners = places, corners
    if rebuilt:
        dimension.purgeTouched()        # nothing to rebuild for it


def after_save(dimension, prop):
    """The change of prop is the places being taken off dimension again that it was given for the file (_lend)."""
    steps = _INSTALLED[0].steps.get(dimension.Document.Name) if _INSTALLED else None
    return bool(steps and steps.giving) and prop in ("SavedGeometry", "BoxCorners")


def give_places(doc, waiting):
    """The noted places back to the dimensions whose lines are drawn there again; they leave waiting."""
    for name, noted in list(waiting.items()):
        dimension = doc.getObject(name)
        now = _numbers_of(dimension) if dimension else None
        if not now or now[0] != noted[0] or now[1]:     # deleted, on another line, or noted by FreeCAD meanwhile
            del waiting[name]
        elif _drawn_there(dimension, noted[1]):
            _set_places(dimension, *noted[1:])
            del waiting[name]


class _Observer:
    def __init__(self):
        self.steps = {}

    def slotBeforeChangeObject(self, obj, _prop):
        self._before_undo(obj)

    def slotDeletedObject(self, obj):
        self._before_undo(obj)

    def _before_undo(self, obj):
        """The first change of an Undo or Redo: what the dimensions measure, while they still do."""
        doc = obj.Document
        if doc is None or not doc.Transacting:
            return
        steps = self.steps.get(doc.Name)
        if steps is None or steps.places is not None or not any(s.turns for s in steps.done + steps.undone):
            return
        steps.places = {}
        try:
            from . import breakkeep
            steps.places = breakkeep.places(doc)
        except Exception as error:
            _fw_log("dimundo before", error)

    def _undone(self, doc, steps, step):
        """places serve the dimensions whose view a step broke or turned, not those that a step put on something else."""
        from . import breakkeep
        for name, noted in list((steps.places or {}).items()):
            look = breakkeep.look_of(doc, name)
            if look is None or look == noted[1] and step.name_of(name, step.before) != step.name_of(name, step.after):
                del steps.places[name]
            elif look != noted[1]:
                noted[1:] = look, True

    def slotOpenTransaction(self, doc, name):
        try:
            numbers = _numbers(doc)
            steps = self.steps.get(doc.Name)
            if steps is None:
                if not numbers:
                    return              # no drawing in it
                steps = self.steps[doc.Name] = _Steps()
            for dimension, noted in steps.waiting.items():
                if dimension in numbers and numbers[dimension][0] == noted[0]:
                    numbers[dimension] = noted
            steps.done.append(_Step(name, numbers))
            steps.undone, steps.open, steps.count = [], True, doc.UndoCount
            del steps.done[:-LIMIT]
        except Exception as error:
            _fw_log("dimundo open", error)

    def slotCommitTransaction(self, doc):
        steps = self.steps.get(doc.Name)
        if steps:
            steps.open, steps.count = False, doc.UndoCount

    def slotChangedObject(self, obj, prop):
        if prop in TURNS and obj.isDerivedFrom("TechDraw::DrawView"):
            steps = self.steps.get(obj.Document.Name)
            if steps and steps.open and steps.done:
                steps.done[-1].turns = True
        if prop not in NOTED:           # (called for every change of everything)
            return
        try:
            doc = obj.Document
            steps = self.steps.get(doc.Name)
            # (another count: a step was undone and cosmeticsafe is told first)
            if steps and steps.done and not steps.giving and not doc.Transacting and steps.count == doc.UndoCount:
                numbers = _numbers_of(obj)
                if numbers:
                    steps.done[-1].after[obj.Name] = numbers
        except Exception as error:
            _fw_log("dimundo change", error)

    def slotAbortTransaction(self, doc):
        steps = self.steps.get(doc.Name)
        if steps and steps.open and steps.done:
            steps.open, steps.count = False, doc.UndoCount
            self._give_back(doc, steps, steps.done.pop().before)

    def slotUndoDocument(self, doc):
        steps, names = self.steps.get(doc.Name), doc.RedoNames
        while steps and steps.done and names:
            step = steps.done.pop()
            if step.name == names[0]:   # (FreeCAD keeps no step without a change)
                steps.undone.append(step)
                steps.count = doc.UndoCount
                self._give_back(doc, steps, step.before)
                self._undone(doc, steps, step)
                break

    def slotRedoDocument(self, doc):
        steps, names = self.steps.get(doc.Name), doc.UndoNames
        if steps and steps.undone and names and steps.undone[-1].name == names[0]:
            step = steps.undone.pop()
            steps.done.append(step)
            steps.count = doc.UndoCount
            self._give_back(doc, steps, dict(step.after))
            self._undone(doc, steps, step)

    def slotRecomputedDocument(self, doc):
        steps = self.steps.get(doc.Name)
        if steps is None:
            if not doc.findObjects("TechDraw::DrawViewDimension"):
                return
            steps = self.steps[doc.Name] = _Steps()
        if not App.GuiUp:
            self._drawn(doc, steps)
        elif not steps.looking:
            from . import drawready
            steps.looking = True
            name = doc.Name

            def drawn():
                steps.looking = False
                if self.steps.get(name) is steps:       # not closed meanwhile
                    self._drawn(App.getDocument(name), steps)
            drawready.when_drawn(drawn)

    def _put_back(self, doc, steps):
        places, steps.places = steps.places, None
        if places:
            try:
                from . import breakkeep
                for name in breakkeep.put_back(doc, places):
                    steps.waiting.pop(name, None)
            except Exception as error:
                _fw_log("dimundo on the part", error)

    def _drawn(self, doc, steps):
        if steps.waiting:
            self._give_places(doc, steps)
        self._put_back(doc, steps)
        try:
            find_again(doc)
        except Exception as error:
            _fw_log("dimundo find", error)

    def slotBeforeRecomputeDocument(self, doc):
        steps = self.steps.get(doc.Name)
        if steps and steps.waiting:
            from . import tdclose
            tdclose.finish(starting=True)
            self._after_save(doc, steps)                # (a save that failed)
            self._give_places(doc, steps)

    def slotStartSaveDocument(self, doc, _path):
        """A save between Undo and the drawing's rebuild: the file gets the places too."""
        steps = self.steps.get(doc.Name)
        if steps and (steps.waiting or steps.places):
            from . import tdclose
            tdclose.finish()
            self._give_places(doc, steps)
            self._put_back(doc, steps)
            self._lend(doc, steps)

    def slotFinishSaveDocument(self, doc, _path):
        steps = self.steps.get(doc.Name)
        if steps:
            self._after_save(doc, steps)

    def slotDeletedDocument(self, doc):
        self.steps.pop(doc.Name, None)

    def _give_back(self, doc, steps, numbers):
        steps.giving = True
        try:
            steps.waiting = give_back(doc, numbers) or steps.waiting
        except Exception as error:
            _fw_log("dimundo", error)
        finally:
            steps.giving = False

    def _give_places(self, doc, steps):
        steps.giving = True
        try:
            give_places(doc, steps.waiting)
        except Exception as error:
            _fw_log("dimundo places", error)
        finally:
            steps.giving = False

    def _lend(self, doc, steps):
        steps.giving = True
        try:
            for name, noted in steps.waiting.items():
                steps.lent.append(name)
                _set_places(doc.getObject(name), *noted[1:])
        except Exception as error:
            _fw_log("dimundo save", error)
        finally:
            steps.giving = False

    def _after_save(self, doc, steps):
        lent, steps.lent, steps.giving = steps.lent, [], True
        try:
            for name in lent:
                if name in steps.waiting and doc.getObject(name):
                    _set_places(doc.getObject(name), [], [])
        except Exception as error:
            _fw_log("dimundo saved", error)
        finally:
            steps.giving = False


_INSTALLED = []


def install():
    if not _INSTALLED:
        cosmeticsafe.install()          # first in line: it gives dimensions on cosmetic lines their numbers again as well
        _INSTALLED.append(_Observer())
        App.addDocumentObserver(_INSTALLED[0])
