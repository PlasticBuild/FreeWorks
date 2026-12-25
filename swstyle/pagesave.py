# SPDX-License-Identifier: LGPL-2.1-or-later
"""What a file gets when it is saved while a PropertyManager is open.

The open page changes what is on the screen: Edit Feature on an earlier step shows that step and hides the
last one, and a new Fillet page shows the part before the fillet. FreeCAD writes what is on the screen, so
the saved file opened with an earlier step in place of the finished part. Every save made with a page open
(Save, Save As, the copy for crash recovery) now writes each body with its last feature showing. The screen
goes back to what the page shows as soon as the file is written.

Two pages preview with less work than OK does (Flex builds a coarser body, Fillet leaves its slow steps out)
and a Fillet, Chamfer, Draft or Shell page does not rebuild the body behind it. The file gets the feature as
OK would make it, and the body with it; the recovery copy only the second, so it never makes the user wait.
"""
import sys

import FreeCAD as App
import FreeCADGui as Gui

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def _page_in(doc):
    """A page is open in doc. FreeCAD keeps one per document; the active document's answers when asked."""
    try:
        if App.ActiveDocument is doc:
            return bool(Gui.Control.activeDialog())
        gdoc = Gui.getDocument(doc.Name)
        return bool(gdoc.getInEdit()) or bool(doc.HasPendingTransaction)
    except Exception as err:
        _fw_log("pagesave.py:page", err)
        return False


FINISH = ("flex", "filletpm")       # modules with full_for_save(doc): a preview that OK would build better


def _finish(doc):
    for name in FINISH:
        module = sys.modules.get("%s.%s" % (__package__, name))
        if module is None:
            continue
        try:
            module.full_for_save(doc)
        except Exception as err:
            _fw_log("pagesave.py:%s" % name, err)


def bodies(doc):
    """While a page is open: each body that only has to take over its last feature does so now."""
    try:
        if not _page_in(doc):
            return
        for body in doc.findObjects("PartDesign::Body"):
            tip = body.Tip
            if tip is None or "Touched" not in body.State or not {"Touched", "Invalid"}.isdisjoint(tip.State):
                continue
            if tip.Shape.isNull() or any("Touched" in o.State for o in body.Group):
                continue
            body.recompute()
            body.purgeTouched()
    except Exception as err:
        _fw_log("pagesave.py:bodies", err)


def _start_step(doc):
    """FreeCAD starts the step of a page in the file with its first change. Nothing is typed yet: start it now,
    or it starts during the save, and that would count as an edit too."""
    if App.getActiveTransaction() and not doc.HasPendingTransaction and doc.Objects:
        obj = doc.Objects[0]
        text = obj.Label2           # a remark; no step of the part depends on it, so nothing is rebuilt
        obj.Label2 = text + " "
        obj.Label2 = text


def before_save(doc):
    """Save and Save As call this first: from there on a change of the part would count as an edit made during
    the save."""
    try:
        if doc is not None and _page_in(doc):
            _finish(doc)
            bodies(doc)
            _start_step(doc)
    except Exception as err:        # never in the way of the save itself
        _fw_log("pagesave.py:before", err)


def _steps(body):
    return [f for f in body.Group if f.isDerivedFrom("PartDesign::Feature")]


class _Watch:
    def __init__(self):
        self.was = {}       # document name -> [(feature, it was showing)]
        self.unpickable = {}        # document name -> the feature of the page, which waits for a pick
        self.origins = {}       # document name -> {(origin, part of it): it was showing before the page opened}
        self.axes = {}          # document name -> [(origin part, it is showing on the page)]
        self.lent = {}          # document name -> the looks the open assembly page gave to components

    def slotOpenTransaction(self, doc, _name):
        """The step of a page starts before its panel is built: what the origins show then is what they show
        again when the page closes."""
        try:
            if not Gui.Control.activeDialog():
                self.origins[doc.Name] = {o.Name: bool(o.Visibility) for origin in doc.findObjects("App::Origin")
                                          for o in [origin] + list(origin.OriginFeatures)}
        except Exception as err:
            _fw_log("pagesave.py:origins", err)

    def slotStartSaveDocument(self, doc, _path):
        for kept in (self.was, self.unpickable, self.axes, self.lent):
            kept.pop(doc.Name, None)        # of a save that failed (disk full, no access): FreeCAD tells no end of
                                            # it, and the page may be closed by now. The next save hid components
        self._looks(doc)
        try:
            if not _page_in(doc):
                return
            bodies(doc)         # a save that did not ask before_save (FreeCAD's Save All, the parts of an assembly)
            self._pickable(doc)
            self._origins(doc)
            was = []
            for body in doc.findObjects("PartDesign::Body"):
                tip = body.Tip
                if tip is None or not tip.isDerivedFrom("PartDesign::Feature") or tip.ViewObject.Visibility:
                    continue
                steps = [(f, bool(f.ViewObject.Visibility)) for f in _steps(body)]
                if not any(on for _f, on in steps) or tip.Shape.isNull():
                    continue            # the body shows none of its steps: the user hid them
                was += steps
                tip.ViewObject.Visibility = True        # the body hides the others
                for f, _on in steps:
                    if f is not tip and f.ViewObject.Visibility:
                        f.ViewObject.Visibility = False
            if was:
                self.was[doc.Name] = was
                from . import cleanfiles
                if doc.Name in cleanfiles._held:        # it had its turn already and noted what shows
                    cleanfiles._note_hidden(doc)
        except Exception as err:
            _fw_log("pagesave.py:save", err)

    def _pickable(self, doc):
        """While a page of FreeCAD waits for a pick (the axis of a Revolve, a face for Up To Surface) its feature
        cannot be clicked. The file must not say so: nothing would turn that on again after opening."""
        view = Gui.getDocument(doc.Name).getInEdit()
        if view is not None and view.isDerivedFrom("PartDesignGui::ViewProvider") and not view.Selectable:
            from . import cleanfiles
            modified = cleanfiles._modified(doc)
            view.Selectable = True
            cleanfiles._keep_modified(doc, modified)
            self.unpickable[doc.Name] = view

    def _origins(self, doc):
        """A page of FreeCAD shows the axes of the body while it is open (Revolve does). The file opens without."""
        if Gui.getDocument(doc.Name).getInEdit() is None:
            return
        axes = []
        for name, on in self.origins.get(doc.Name, {}).items():
            o = doc.getObject(name)
            if o is not None and bool(o.Visibility) != on:
                axes.append((o, not on))
        if axes:
            from . import cleanfiles
            modified = cleanfiles._modified(doc)
            self.axes[doc.Name] = axes
            for o, on in axes:
                o.Visibility = not on
            cleanfiles._keep_modified(doc, modified)

    def _looks(self, doc):
        """Not only while a page is open: Edit Component and Assembly Visualization restyle components too."""
        from . import cleanfiles, lentlooks
        try:
            modified = cleanfiles._modified(doc)
            lent = lentlooks.take_back(doc)
            if lent:
                self.lent[doc.Name] = lent
                cleanfiles._keep_modified(doc, modified)
                if doc.Name in cleanfiles._held:        # it had its turn already and noted what shows
                    cleanfiles._note_hidden(doc)
        except Exception as err:
            _fw_log("pagesave.py:looks", err)

    def slotFinishSaveDocument(self, doc, _path):
        lent = self.lent.pop(doc.Name, None)
        if lent:
            from . import cleanfiles, lentlooks
            modified = cleanfiles._modified(doc)
            lentlooks.lend(doc, lent)
            cleanfiles._keep_modified(doc, modified)
        axes = self.axes.pop(doc.Name, None)
        if axes:
            from . import cleanfiles
            modified = cleanfiles._modified(doc)
            for o, on in axes:
                try:
                    o.Visibility = on
                except Exception as err:
                    _fw_log("pagesave.py:axes", err)
            cleanfiles._keep_modified(doc, modified)
        view = self.unpickable.pop(doc.Name, None)
        if view is not None:
            from . import cleanfiles
            try:
                modified = cleanfiles._modified(doc)
                view.Selectable = False
                cleanfiles._keep_modified(doc, modified)
            except Exception as err:
                _fw_log("pagesave.py:pickable", err)
        was = self.was.pop(doc.Name, None)
        if not was:
            return
        from . import cleanfiles
        modified = cleanfiles._modified(doc)
        for f, on in sorted(was, key=lambda row: row[1]):       # the one that shows comes last: it hides the others
            try:
                if f.ViewObject.Visibility != on:
                    f.ViewObject.Visibility = on
            except Exception as err:
                _fw_log("pagesave.py:saved", err)
        cleanfiles._keep_modified(doc, modified)        # a recovery copy leaves the part as changed as it was

    def slotDeletedDocument(self, doc):
        self.was.pop(doc.Name, None)
        self.unpickable.pop(doc.Name, None)
        self.origins.pop(doc.Name, None)
        self.axes.pop(doc.Name, None)
        self.lent.pop(doc.Name, None)


_watch = None


def install():
    global _watch
    if _watch is None:
        _watch = _Watch()
        App.addDocumentObserver(_watch)
