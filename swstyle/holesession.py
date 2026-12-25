# SPDX-License-Identifier: LGPL-2.1-or-later
"""The Positions tab of a hole that is already in the part: Advanced Hole, and Edit Feature on a Hole Wizard hole.

SOLIDWORKS opens the sketch with the hole centers on the feature's page. They can be dragged, dimensioned and related there,
and the page goes on: OK keeps it all as one Undo step, Cancel gives back the part as it was when the page opened, and the
Type tab goes back to the sizes. The feature stays in the part meanwhile, it follows its sketch when that closes.

An Edit begins with the first change to Positions and goes from tab to tab until OK or Cancel: the page of the sizes has it
as long as it is open, then holewizard.py, which watches the sketch. holeposition.py shows the page, as for a new hole.
"""
import FreeCAD as App
import FreeCADGui as Gui

SKETCH = "Sketcher::SketchObject"
_reopening = []     # the Edit whose page with the sizes opens again just now


def _log(site, err):
    App.Console.PrintLog("FreeCAD holesession %s: %s\n" % (site, err))


def undo_list(doc):
    """The finished steps, the latest first. FreeCAD puts the step still open in front of them."""
    names = list(doc.UndoNames)
    return names[1:] if doc.HasPendingTransaction else names


def steps_since(doc, mark):
    """How many steps were made since this holewizard.Mark. None when FreeCAD has dropped the oldest of them: its Undo list
    holds a limited number."""
    return mark.count if not mark.lost and 0 <= mark.count <= len(undo_list(doc)) else None


def take_back(doc, mark, hole=None, body=None, slip=False):
    """Cancel: the document as it was at this mark, with nothing of it to undo or redo. hole: what Cancel leaves in the part,
    body: the part. slip: it was Esc, which also ends the tools of Positions, so one press too many is easily made: one Redo
    brings it all back. False, and nothing done, when the Undo list does not reach back that far."""
    from . import asmundo, holewizard, pagestep, simplefeature, sketchexit, sketchstart
    pagestep._pages.pop(doc.Name, None)         # what it would take back for this page is among the steps here
    if doc.HasPendingTransaction:
        doc.abortTransaction()
    count = steps_since(doc, mark)
    if count is None:
        return False
    saved = mark.saved
    if slip and undo_list(doc)[count:count + 1] == ["Body"] and sketchstart.give_up_taken(body):
        count += 1                              # an imported solid became this body for the hole
    if slip and count > 1:
        holewizard.join_steps(doc, "Esc", count)
    with sketchexit.own_undo(doc):
        for _ in range(count):
            asmundo.run(doc, doc.undo)
    if not slip:
        simplefeature._no_redo(doc, hole)
    doc.recompute()
    if body is not None and body in doc.Objects:
        simplefeature._show_tip(body)
    if saved:
        nothing_to_save(doc, mark)
    return True


def nothing_to_save(doc, mark):
    """Cancel gave back the file as it was saved: closing it doesn't ask. Also after what the views do a moment later."""
    from PySide import QtCore

    def say():
        try:
            if mark.count == 0 and not mark.lost and not doc.HasPendingTransaction \
                    and App.listDocuments().get(mark.doc) is doc and not Gui.Control.activeDialog():
                Gui.getDocument(mark.doc).Modified = False
        except Exception as error:
            _log("nothing to save", error)
    say()
    QtCore.QTimer.singleShot(0, say)


def put_back(doc, saved):
    """More steps than FreeCAD keeps: the sketch gets its centers back in a step of its own. saved: a sketchexit.Snapshot."""
    doc.openTransaction("Discard hole positions")
    try:
        saved.restore()
        doc.recompute()
        doc.commitTransaction()
    except Exception as error:
        _log("put back", error)
        doc.abortTransaction()


def going_on(hole):
    """The Edit that the page now opening for this feature goes on with, or None."""
    return next((edit for edit in _reopening if edit.hole is hole), None)


class Edit:
    """hole: the feature. before: a holewizard.Mark in the Undo list, set when its page opened. reopen: opens its Type page.
    sizes: called with the feature when Positions closes, for what the page itself can change (a slot's angle)."""

    def __init__(self, hole, before, reopen, sizes=None):
        self.hole, self.doc, self.name = hole, hole.Document, hole.Name
        self.title = hole.Label
        self.before, self.reopen, self.sizes = before, reopen, sizes
        self.sketch = self.saved = None

    def live(self):
        try:
            return self.doc in App.listDocuments().values() and self.doc.getObject(self.name) is self.hole
        except ReferenceError:
            return False

    def steps(self):
        """How many steps were made since the page opened, or None."""
        return steps_since(self.doc, self.before)

    # ----------------------------------------------------------------- to the sketch
    def open(self, sketch, spec, new=False):
        """The sketch with the hole centers, with the Hole Position page. spec: what the page shows the holes with."""
        from . import holewizard, sketchexit
        self.sketch = sketch
        if self.saved is None and not new:
            self.saved = sketchexit.Snapshot(sketch)
        if not holewizard.edit_positions(sketch, spec, self):
            self.done()

    # ----------------------------------------------------------------- the ways out of it
    def closed(self, spec, options):
        """OK, the confirmation corner or Exit Sketch: the hole goes to its centers."""
        if self.live():
            self._settle(spec, options)
            self.done()

    def back(self, spec, options):
        """The Type tab: the centers stay, and the page with the sizes opens."""
        if not self.live():
            return
        self._settle(spec, options)
        _reopening.append(self)
        try:
            self.reopen(self.hole)
        finally:
            _reopening.remove(self)

    def _settle(self, spec, options):
        """What the page holds beside the sketch: centers to skip, holes on the ends of lines, a slot's angle."""
        from . import holewizard
        doc, sketch = self.doc, self.sketch
        try:
            added = holewizard._position_plan(sketch, options=options)[1] if options is not None else []
            turned = self.sizes is not None and self.sizes(self.hole, spec, False)
            if not (added or turned or options is not None and options.convert):
                return
            doc.openTransaction("Edit %s" % self.title)
            if added or options is not None and options.convert:
                holewizard.endpoint_positions(sketch, options=options)
            if turned:
                self.sizes(self.hole, spec, True)
            doc.recompute()
            doc.commitTransaction()
        except Exception as error:
            _log("settle", error)
            if doc.HasPendingTransaction:
                doc.abortTransaction()

    def done(self):
        """OK on either tab: everything since the page opened is one Undo step."""
        if not self.live():
            return
        count = self.steps()
        if count is not None and count > 1:
            from . import holewizard
            holewizard.join_steps(self.doc, self.name, count)
        Gui.Selection.clearSelection()

    def moved(self):
        """The centers are not as they were when the page opened: there is something for Redo to bring back."""
        return self.saved is None or self.saved.changed()

    def cancel(self, slip=False):
        """Cancel on either tab: the part as it was when the page opened. slip: see take_back."""
        doc = self.doc
        if doc not in App.listDocuments().values():
            return
        hole = self.hole if self.live() else None
        body = hole.getParentGeoFeatureGroup() if hole is not None else None
        if not take_back(doc, self.before, hole, body, slip):
            self._put_back()

    def _put_back(self):
        """More steps than FreeCAD keeps: the sketch gets its centers back in a step of its own."""
        if self.saved is None or not self.live():
            App.Console.PrintWarning("%s: Undo does not reach back to where this began. The hole was kept.\n" % self.title)
            return
        put_back(self.doc, self.saved)


class New:
    """A Hole Wizard hole that is not made yet: from the start of its position sketch until OK or Cancel. sketch: one picked
    for it, which was there before."""

    def __init__(self, doc, sketch=None):
        from . import holewizard, sketchexit
        self.doc, self.before = doc, holewizard.Mark(doc)
        self.saved = sketchexit.Snapshot(sketch) if sketch is not None else None

    def steps(self):
        return steps_since(self.doc, self.before)

    def made(self, hole):
        """OK: the hole, its sketch and everything since are one step to Undo and Redo."""
        from . import holewizard
        if holewizard._start.get(self.doc.Name) is self:
            del holewizard._start[self.doc.Name]
        count = self.steps()
        if count is not None and count > 1:
            holewizard.join_steps(self.doc, hole.Name, count)

    def cancel(self, body=None, slip=False):
        """Nothing stays: a new sketch goes, one picked for the hole is as it was, and so is an imported solid that became a
        body for it. slip: see take_back. False when it could not be done here."""
        doc = self.doc
        try:
            if (doc not in App.listDocuments().values() or App.ActiveDocument is not doc
                    or Gui.ActiveDocument.getInEdit() is not None or Gui.Control.activeDialog()):
                return False
            if not take_back(doc, self.before, body=body, slip=slip):
                if self.saved is None or self.saved.sketch() is None:
                    return False
                put_back(doc, self.saved)
            if body is not None and body in doc.Objects:
                from . import sketchstart
                sketchstart.given_up(body)
            return True
        except Exception as error:
            _log("cancel", error)
            return False
