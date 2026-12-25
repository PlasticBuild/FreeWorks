# SPDX-License-Identifier: LGPL-2.1-or-later
"""Nothing is built from a sketch that another feature spoiled.

OpenCascade widens the tolerance of corners in place while it builds a feature, and those corners are the sketch's own: a
revolve that fails can leave a sketch with corners of 5 mm. The sketch looks as before and is saved like that, but what
is built from it later is wrong without a message (a Revolved Cut of 254.5 mm3 took away 203.6). Computing the sketch again
gives it new corners.

So such a sketch is made again as soon as the feature that did it is done, and before a rebuild. One that came with the
file is touched instead: what was built from it has to be built again too.
"""
import FreeCAD as App
import Part

_SEEN = set()
SKETCH = "Sketcher::SketchObject"
HELPER = "Part::Part2DObjectPython"     # Thin Feature, From and Selected Contours build from one, made from the sketch
WIDEST = 1e-3                           # mm; a sketch's own corners are at 1e-7
_own = {}           # (document, sketch) -> its widest corner as it came out by itself
_from_file = set()  # (document, sketch) that was spoiled when the file was opened
_busy = []


def _fw_log(site, err):
    if site not in _SEEN:
        _SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def _key(sketch):
    return sketch.Document.Name, sketch.Name


def _widest(sketch):
    shape = sketch.Shape
    return 0.0 if shape.isNull() else shape.getTolerance(1, Part.Vertex)


def _spoiled(sketch):
    return "Invalid" not in sketch.State and _widest(sketch) > max(WIDEST, 2 * _own.get(_key(sketch), 0.0))


def _flat(objects):
    return [o for o in objects if o.TypeId in (SKETCH, HELPER)]


def _compute(obj):
    waiting = "Touched" in obj.State
    obj.recompute()
    if not waiting:
        obj.purgeTouched()      # FreeCAD leaves an object touched when it is computed by itself


def _clean(obj):
    """Make the spoiled sketches obj is built from again. True when there was one."""
    found = False
    for sketch in _flat(obj.OutList):
        if _spoiled(sketch) or sketch.TypeId == HELPER and _clean(sketch):
            _clean(sketch)
            _compute(sketch)
            _own[_key(sketch)] = _widest(sketch)
            found = True
    return found


def opened(doc):
    _from_file.update(_key(sketch) for sketch in _flat(doc.Objects) if _spoiled(sketch))


def before(doc):
    """A rebuild starts: no sketch in it may be spoiled."""
    for sketch in _flat(doc.Objects):
        key = _key(sketch)
        if key in _from_file or key not in _own and _spoiled(sketch):
            _from_file.discard(key)
            sketch.touch()
        elif "Touched" not in sketch.State and _spoiled(sketch):
            _compute(sketch)
        _own.setdefault(key, 0.0)


def after(obj):
    """obj was built: a sketch of it that is spoiled now is made again, and obj from that."""
    if _clean(obj) and obj.isValid():
        _compute(obj)           # a feature before this one may have spoiled it
        _clean(obj)


class _Watch:
    def _run(self, doc, work, *what):
        if _busy or doc.Restoring or getattr(doc, "Transacting", False):
            return
        _busy.append(1)
        try:
            work(*what)
        except Exception as err:
            _fw_log("cleansketch.py:" + work.__name__, err)
        finally:
            _busy.pop()

    def slotBeforeRecomputeDocument(self, doc):
        self._run(doc, before, doc)

    def slotRecomputedObject(self, obj):
        self._run(obj.Document, after, obj)
        if obj.TypeId in (SKETCH, HELPER):
            _own[_key(obj)] = _widest(obj)

    def slotRecomputedDocument(self, doc):
        # a feature that failed in a rebuild is not reported by itself
        for obj in doc.Objects:
            if "Invalid" in obj.State:
                self._run(doc, after, obj)

    def slotDeletedDocument(self, doc):
        for key in [k for k in _own if k[0] == doc.Name]:
            del _own[key]
        _from_file.difference_update([k for k in _from_file if k[0] == doc.Name])


_watch = []


def install():
    if not _watch:
        _watch.append(_Watch())
        App.addDocumentObserver(_watch[0])
        if App.GuiUp:
            from . import restorehook
            restorehook.on_restored(opened)
