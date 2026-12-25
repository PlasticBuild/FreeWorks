# SPDX-License-Identifier: LGPL-2.1-or-later
"""Quicker rebuilds of a part with a pattern of many holes, pockets or bosses.

FreeCAD divides the shown feature and the Body into triangles again at each rebuild. On a flat face with hundreds of
outlines OpenCascade's usual way takes seconds, twice (a plate with 500 holes: 19 s for a new hole size, 4 s this way), see
quickmesh. This module picks the quicker way for a whole rebuild while such a part is on the screen, whatever starts it
(a sketch, a dimension, a pattern's page, Undo), and looks at every mesh afterwards. Switch QuickHoleMesh (on), as there."""
import contextlib
import os

import FreeCAD as App

from . import quickmesh

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def _shown(obj):
    return obj.isDerivedFrom("PartDesign::Feature") and obj.ViewObject is not None and obj.ViewObject.Visibility


def _tips(doc):
    for body in doc.findObjects("PartDesign::Body"):
        tip = body.Tip
        if tip is not None and hasattr(tip, "Shape") and not tip.Shape.isNull() and body.ViewObject is not None \
                and body.ViewObject.Visibility:
            yield tip


class _Watch:
    def __init__(self):
        self.on = False         # this one has set the quicker way
        self.held = 0           # inside meshing(): it stays set
        self.meshed = []

    def _set(self, on):
        if on and not self.on and quickmesh.KEY not in os.environ:
            os.environ[quickmesh.KEY] = "delabella"
            self.on = True
        elif not on and self.on and not self.held:
            os.environ.pop(quickmesh.KEY, None)
            self.on = False

    def _of(self, docs):
        out = []
        for obj in self.meshed:
            try:
                if any(obj.Document is d for d in docs):
                    out.append(obj)
            except Exception as error:      # (deleted since)
                _fw_log("quickpattern.py:of", error)
        return out

    def slotBeforeRecomputeDocument(self, doc):
        try:
            if self.on and self.held:
                return
            self._set(False)        # (a rebuild that was stopped with Esc can have left it on)
            # (one document's rebuild can start another's: what the first has meshed is still looked at when it ends)
            busy = [d for d in App.listDocuments().values() if d is not doc and d.Recomputing]
            self.meshed = self._of(busy)
            self._set(quickmesh.on() and any(quickmesh.fits(tip.Shape, quickmesh.few_others()) for tip in _tips(doc)))
        except Exception as error:
            _fw_log("quickpattern.py:before", error)

    def slotRecomputedObject(self, obj):
        try:
            if not quickmesh.on() or not _shown(obj) or obj.Shape.isNull():
                return
            if self.on:
                self.meshed.append(obj)
            self._set(quickmesh.fits(obj.Shape, quickmesh.few_others()))     # (the Body comes next)
        except Exception as error:
            _fw_log("quickpattern.py:object", error)

    def slotRecomputedDocument(self, doc):
        self._set(False)
        if self.held:
            return
        meshed = self._of([doc])
        self.meshed = [obj for obj in self.meshed if obj not in meshed]
        for obj in meshed:
            try:
                quickmesh.check(obj)
            except Exception as error:
                _fw_log("quickpattern.py:after", error)

    def slotDeletedDocument(self, doc):
        self._set(False)
        self.meshed = self._of([d for d in App.listDocuments().values() if d is not doc])


_watch = None


@contextlib.contextmanager
def meshing(doc, *others):
    """What FreeCAD meshes inside, outside of a rebuild too (Undo, a page that closes and shows the finished feature), is
    meshed the quicker way when what is on the screen, or one of the others, is such a part."""
    w = _watch
    if w is None or w.on or doc is None:
        yield
        return
    try:
        shapes = [o.Shape for o in list(_tips(doc)) + [o for o in others if o is not None and hasattr(o, "Shape")]]
        w._set(quickmesh.on() and any(not s.isNull() and quickmesh.fits(s, quickmesh.few_others()) for s in shapes))
    except Exception as error:
        _fw_log("quickpattern.py:meshing", error)
    if not w.on:
        yield
        return
    outer, w.held, w.meshed = w.meshed, 1, []
    try:
        yield
    finally:
        meshed, w.held, w.meshed = w.meshed, 0, outer
        w._set(False)
        try:
            tips = list(_tips(doc)) if doc in App.listDocuments().values() else []
        except Exception as error:
            tips = []
            _fw_log("quickpattern.py:tips", error)
        for obj in tips + [o for o in meshed if o not in tips]:     # (a shown feature that is no tip, or one of another document)
            try:
                quickmesh.check(obj)
            except Exception as error:
                _fw_log("quickpattern.py:meshed", error)


def before(obj, shape):
    """A feature gets this shape now, in a rebuild: it is meshed at once when the feature is shown."""
    try:
        if _watch is not None and not _watch.on and obj.Document.Recomputing and _shown(obj) and quickmesh.on():
            _watch._set(quickmesh.fits(shape, quickmesh.few_others()))
    except Exception as error:
        _fw_log("quickpattern.py:shape", error)


def install():
    global _watch
    if _watch is None and App.GuiUp:
        _watch = _Watch()
        App.addDocumentObserver(_watch)
