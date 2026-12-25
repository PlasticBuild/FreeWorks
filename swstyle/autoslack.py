# SPDX-License-Identifier: LGPL-2.1-or-later
"""Bosses and cuts get FreeCAD's own small tolerance again (FuzzyTolerance -1, "determine value").

When two outlines of a part lie a millionth of a millimetre apart, OpenCascade needs a little slack to see that they
meet. FreeCAD 1.1 gave it to every Part Design feature; 26.3 starts new features with 0, "none". Without it a boss or a
cut can come out wrong, and nothing says so: material missing or left over, all features "Up-to-date". It also
stretches the corners of the feature before it, and of that one's sketch, IN PLACE by centimetres, so that every later
rebuild of the part is wrong as well, even back at the size that was right.

So a new feature gets -1, and so do the features of an opened part that still have 0, before they are built again: when
the part is rebuilt or one of them is opened with Edit Feature. That does not mark them as changed, and does not build
them. A part that is only looked at stays as it was saved. A sketch or a feature that was saved with stretched corners
is built again once, with the rest. Undo and Redo of the step that gave it put the 0 back or take it away again: they
leave the value alone, or the whole part would be built again for nothing.

A modelled thread (a Hole with Threaded and Model Thread) is the exception. With the slack, FreeCAD 26.3 loses the bore of
a tapered one and cuts only the groove of its thread, and a later cut across a thread, tapered or straight, comes out
wrong or is no valid solid. So such a hole, and every feature built on it, has 0, as FreeCAD gives it.

Any other value stays. Who wants no slack on one feature gives it a tiny value (0.0000001).
Switch (Mod/FreeWorks): FeatureSlack. FW_FEATURE_SLACK=0 for tests.
"""

import os

import FreeCAD as App

PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
AUTO = -1.0
NONE = 0.0
STRETCHED = 0.1             # mm: the corners of a sound feature stay far below this
SKETCH_STRETCHED = 0.001    # mm: a sketch's own corners have 0.0000001

THREAD = ("Threaded", "ModelThread")    # the properties that give a hole a modelled thread

_seen = set()
_changed = {}               # document -> names of features that had 0 and were not looked at since
_undone = {}                # document -> {feature: [whether it waited for a rebuild before, what Undo or Redo changed]}


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level)."""
    if site not in _seen:
        _seen.add(site)
        App.Console.PrintLog("FreeCAD autoslack %s: %s\n" % (site, err))


def on():
    if os.environ.get("FW_FEATURE_SLACK") == "0":
        return False
    return App.ParamGet(PARAMS).GetBool("FeatureSlack", True)


def _busy(doc):
    return bool(getattr(doc, "Restoring", False) or getattr(doc, "Transacting", False))


def _without(obj):
    return obj.TypeId.startswith("PartDesign::") and getattr(obj, "FuzzyTolerance", None) == 0


def _set(obj, value):
    """Another tolerance, without marking the feature as changed."""
    waiting = "Touched" in obj.State
    obj.FuzzyTolerance = value
    if not waiting:
        obj.purgeTouched()


def _on_threads(doc):
    """The names of the holes with a modelled thread, and of everything in the document that is built on them."""
    names = set()
    for hole in doc.findObjects("PartDesign::Hole"):
        if hole.Name not in names and all(getattr(hole, prop, False) for prop in THREAD):
            names.add(hole.Name)
            names.update(obj.Name for obj in hole.InListRecursive if obj.Document is doc)
    return names


def _keep(doc):
    """What has to do with a modelled thread has no slack. Returns the names."""
    names = _on_threads(doc)
    for name in names:
        obj = doc.getObject(name)
        if obj.TypeId.startswith("PartDesign::") and getattr(obj, "FuzzyTolerance", None) == AUTO:
            _set(obj, NONE)
    return names


def _give(doc):
    """The features of a document that have 0 get the automatic value. They stay as they are until something builds them."""
    threads = _keep(doc)
    for obj in doc.findObjects("PartDesign::Feature"):
        if not _without(obj) or obj.Name in threads:
            continue
        _set(obj, AUTO)
        _changed.setdefault(doc.Name, set()).add(obj.Name)


def _corner(obj):
    """The largest corner tolerance of an object's shape."""
    import Part
    shape = getattr(obj, "Shape", None)
    return 0.0 if shape is None or shape.isNull() else shape.getTolerance(1, Part.Vertex)


def _sketches(obj):
    """The sketches a feature is made of."""
    links = [getattr(obj, "Profile", None), getattr(obj, "Spine", None)] + list(getattr(obj, "Sections", None) or ())
    links = [link[0] if isinstance(link, tuple) else link for link in links]
    return [o for o in links if o is not None and o.isDerivedFrom("Sketcher::SketchObject")]


def _mend(doc):
    """What an earlier rebuild without the slack left stretched is built again with the rest."""
    from . import importcheck
    for name in _changed.pop(doc.Name, ()):
        obj = doc.getObject(name)
        if obj is None or importcheck.body_of(obj) is not None:     # importcheck looks after imported bodies
            continue
        if _corner(obj) > STRETCHED:
            obj.touch()
        for sketch in _sketches(obj):
            if _corner(sketch) > SKETCH_STRETCHED:
                sketch.touch()


def _after_undo(doc):
    """Features on which Undo or Redo changed nothing but the tolerance (and whether they are shown) keep it, and are as
    finished as they were before."""
    changed = _undone.pop(doc.Name, None)
    if not changed or not on():
        return
    threads = _on_threads(doc)
    for name, (waiting, props) in changed.items():
        obj = doc.getObject(name)
        if obj is None or waiting or props - {"Visibility"} != {"FuzzyTolerance"}:
            continue
        if _without(obj) and name not in threads:
            obj.FuzzyTolerance = AUTO
        if obj.FuzzyTolerance == (NONE if name in threads else AUTO):
            obj.purgeTouched()


class _Observer(object):
    def slotBeforeChangeObject(self, obj, prop):
        try:
            doc = obj.Document
            if getattr(doc, "Transacting", False) and obj.TypeId.startswith("PartDesign::"):
                changed = _undone.setdefault(doc.Name, {})
                if obj.Name not in changed:
                    changed[obj.Name] = ["Touched" in obj.State, set()]
                changed[obj.Name][1].add(prop)
        except Exception as err:
            _fw_log("undoing", err)

    def slotUndoDocument(self, doc):
        try:
            _after_undo(doc)
        except Exception as err:
            _fw_log("undone", err)

    slotRedoDocument = slotAbortTransaction = slotUndoDocument      # the last: Cancel in a page

    def slotCreatedObject(self, obj):
        try:
            if not _busy(obj.Document) and _without(obj) and on():
                obj.FuzzyTolerance = AUTO
        except Exception as err:
            _fw_log("created", err)

    def slotChangedObject(self, obj, prop):
        """A page builds its feature by itself: a hole that gets a modelled thread, or a new feature on one, is told at once."""
        if prop != "BaseFeature" and prop not in THREAD:
            return
        try:
            if obj.TypeId.startswith("PartDesign::") and not _busy(obj.Document) and on():
                _keep(obj.Document)
        except Exception as err:
            _fw_log("changed", err)

    def slotBeforeRecomputeDocument(self, doc):
        try:
            if _busy(doc) or not on() or not doc.isTouched():
                return
            _give(doc)
            if doc.Name in _changed:
                _mend(doc)
        except Exception as err:
            _fw_log("before", err)

    def slotDeletedDocument(self, doc):
        _changed.pop(doc.Name, None)
        _undone.pop(doc.Name, None)


class _Edit(object):
    def slotInEdit(self, view_provider):
        """A page builds its feature by itself, without a rebuild of the document."""
        from . import editobj
        try:
            obj = editobj.of(view_provider)
            if obj is not None and obj.isDerivedFrom("PartDesign::Feature") and not _busy(obj.Document) and on():
                _give(obj.Document)
        except Exception as err:
            _fw_log("edit", err)


def install():
    if _observers:
        return
    _observers.append(_Observer())
    App.addDocumentObserver(_observers[0])
    if App.GuiUp:
        import FreeCADGui as Gui
        _observers.append(_Edit())
        Gui.addDocumentObserver(_observers[1])


_observers = []
