# SPDX-License-Identifier: LGPL-2.1-or-later
"""A number that a sketch line or a feature once had is never given to another one.

FreeCAD names faces and edges after the sketch line and the feature they come from, by number. While a file is open it
counts on, but on opening it starts again after the highest number that is still in the file. Delete the last hole,
save, open, draw another hole: the new one had the old one's number and with it all its names, and a mate, fillet or
dimension on the deleted hole went to the new one without a word.

So the highest numbers a file ever had are saved with it (a hidden text on the document, only when they are higher than
those in use), and when it opens FreeCAD's counters are put there. Nothing in the model changes.
"""

import contextlib
import json

import FreeCAD as App

PROP = "FwLastNumbers"
SKETCH = "Sketcher::SketchObject"
MOST = 2000         # a file with more numbers to skip than this is left as FreeCAD opens it

_FW_SEEN = set()
_top = {}           # document name -> [highest object number, {sketch's number: highest number in it}]


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def _sketches(doc):
    return [o for o in doc.Objects if o.isDerivedFrom(SKETCH)]


def _outside(sketch):
    """The numbers of the outside edges in a sketch: they come from the same counter."""
    geos = sketch.ExternalGeo[2:]       # after the two axes
    if not geos:
        return []
    import Sketcher
    return [Sketcher.ExternalGeometryFacade(g).Id for g in geos]


def highest(sketch):
    """The highest number in use in a sketch."""
    return max([sketch.getGeometryId(i) for i in range(sketch.GeometryCount)] + _outside(sketch), default=0)


def _newest(sketch):
    """The number of the line drawn last: the quick look after every step."""
    n = sketch.GeometryCount
    return sketch.getGeometryId(n - 1) if n else 0


def _note(doc, look=highest):
    """What is in the document now, added to the highest numbers known of it."""
    known = _top.get(doc.Name)
    if known is None:
        known = _top[doc.Name] = _saved(doc) or [0, {}]
    known[0] = max([known[0]] + [o.ID for o in doc.Objects])
    for s in _sketches(doc):
        known[1][s.ID] = max(known[1].get(s.ID, 0), look(s))
    return known


def seen(sketch):
    """Numbers in the sketch changed places, so the line drawn last may not have the highest one: look at all of them now."""
    try:
        _note(sketch.Document)
    except Exception as err:
        _fw_log("keepnumbers.py:seen", err)


def _saved(doc):
    """[highest object number, {sketch: highest number}] as the file has it; None without one."""
    text = getattr(doc, PROP, "")
    if not text:
        return None
    try:
        top, sketches = json.loads(text)
        return [int(top), {int(k): int(n) for k, n in sketches.items()}]
    except (ValueError, TypeError, AttributeError) as err:
        _fw_log("keepnumbers.py:read", err)
        return None


def store(doc):
    """Before a file is saved: the highest numbers that are no longer in it."""
    top, sketches = _note(doc)
    now = {s.ID: highest(s) for s in _sketches(doc)}
    gone = {str(k): sketches[k] for k, n in sorted(now.items()) if sketches[k] > n}
    text = json.dumps([top, gone]) if gone or top > max([o.ID for o in doc.Objects], default=0) else ""
    if text == getattr(doc, PROP, ""):
        return
    if PROP not in doc.PropertiesList:
        doc.addProperty("App::PropertyString", PROP, "FreeCAD", "The highest numbers ever used in this file")
        doc.setPropertyStatus(PROP, "Hidden")
    setattr(doc, PROP, text)


def _raise_objects(doc, top):
    """FreeCAD counts an object as soon as it is made: empty ones, taken away again."""
    left = top - max([o.ID for o in doc.Objects], default=0)
    if left > MOST:
        _fw_log("keepnumbers.py:too many", "%d numbers" % left)
        return
    for _i in range(left):
        doc.removeObject(doc.addObject("App::DocumentObject", "FwNumber").Name)


def _raise_sketch(sketch, top):
    """A point with the highest number, taken away again: the sketch counts on from there."""
    if highest(sketch) >= top:
        return
    import Part
    touched = "Touched" in sketch.State
    g = sketch.addGeometry(Part.Point(App.Vector()), True)
    try:
        sketch.setGeometryId(g, top)
    finally:
        sketch.delGeometry(g, True)
    if not touched:
        sketch.purgeTouched()


def opened(doc):
    """A file was opened: its counters go to the highest numbers it ever had."""
    if getattr(doc, "Partial", False):
        return
    saved = _saved(doc)
    if saved is not None:
        with _unchanged(doc):
            _raise_objects(doc, saved[0])
            for s in _sketches(doc):
                if s.ID in saved[1]:
                    _raise_sketch(s, saved[1][s.ID])
    _top.pop(doc.Name, None)
    _note(doc)


@contextlib.contextmanager
def _unchanged(doc):
    """What is done to doc makes no Undo step, and the file still counts as not edited."""
    undo = doc.UndoMode if not (doc.UndoCount or doc.RedoCount or doc.HasPendingTransaction) else None
    if undo:
        doc.UndoMode = 0
    try:
        with _clean(doc):
            yield
    finally:
        if undo:
            doc.UndoMode = undo


def _clean(doc):
    try:
        import FreeCADGui as Gui
        if Gui.getDocument(doc.Name) is not None:
            from . import cleanopen
            return cleanopen.unchanged(doc)
    except Exception as err:            # no window
        _fw_log("keepnumbers.py:no window", err)
    return contextlib.nullcontext()


class _Observer:
    def slotCommitTransaction(self, doc):
        try:
            _note(doc, _newest)
        except Exception as err:
            _fw_log("keepnumbers.py:step", err)

    def slotStartSaveDocument(self, doc, _path):
        try:
            if not getattr(doc, "Partial", False):
                store(doc)
        except Exception as err:
            _fw_log("keepnumbers.py:save", err)

    def slotDeletedDocument(self, doc):
        _top.pop(doc.Name, None)


_observer = None


def install():
    global _observer
    if _observer is None:
        _observer = _Observer()
        App.addDocumentObserver(_observer)
        from . import restorehook
        restorehook.on_restored(opened)     # after persistrefs, which first notes how the file was saved
