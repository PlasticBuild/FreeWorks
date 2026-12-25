# SPDX-License-Identifier: LGPL-2.1-or-later
"""Up To Next in Direction 2 when FreeCAD finds no face.

FreeCAD aims one line from the middle of the outline. A ring round a hole aims down the hole, and an outline of which only
a part lies over the solid can aim past it: "No faces found in this direction". pmfields does Direction 1 as a depth, or up
to the face that the outline meets first; this does the same for Direction 2. The feature is marked, so that its page goes
on showing Up To Next, and the depth is found again at every rebuild, inside of it: Undo takes both back in one step.

Switch (Mod/FreeWorks): UpToNextSide2.
"""
import FreeCAD as App

MARK = "SWUpToNext2"
TYPES = ("PartDesign::Pad", "PartDesign::Pocket")
_busy = set()
_listeners = []             # call(feature): its Direction 2 ends at another depth or face now, for the open page


def _fw_log(site, err):
    App.Console.PrintLog("FreeCAD: %s: %s\n" % (site, err))


def on():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("UpToNextSide2", True)


def listen(call):
    _listeners.append(call)


def unlisten(call):
    if call in _listeners:
        _listeners.remove(call)


def has(obj):
    """Whether Direction 2 is an Up To Next that is done as a depth or up to a face."""
    return obj is not None and bool(getattr(obj, MARK, False))


def mark(obj, value):
    if value and MARK not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", MARK, "FreeCAD", "Up To Next in Direction 2, done as a depth or Up To Face")
        obj.setPropertyStatus(MARK, "Hidden")
    if has(obj) != bool(value):
        setattr(obj, MARK, bool(value))


def _set(obj):
    """Ends Direction 2 at the next face of the part as it is now. True when that changed something, None when it meets nothing."""
    from . import pmfields
    depth = pmfields.next_depth(obj, True)
    if depth is not None:
        if obj.Type2 == "Length" and abs(obj.Length2.Value - depth) < 1e-6:
            return False
        obj.Type2, obj.Length2 = "Length", depth
        return True
    face = pmfields.next_face(obj, True)
    if face is None:
        return None
    ref = obj.UpToFace2
    if obj.Type2 == "UpToFace" and ref and ref[0] is obj.BaseFeature and list(ref[1]) == [face]:
        return False
    obj.Type2, obj.UpToFace2 = "UpToFace", (obj.BaseFeature, [face])
    return True


def follow(obj):
    """Looks at a boss or cut that was just rebuilt. True when it was built once more."""
    if getattr(obj, "SideType", "") != "Two sides" or getattr(obj, "Suppressed", False):
        return False
    from . import weldnext
    if weldnext.kept(obj, 2):
        mark(obj, False)                # it ends at a structural member: weldnext follows that
        return False
    lost = obj.Type2 == "UpToFirst" and "Invalid" in obj.State and "No faces found in this direction" in obj.getStatusString()
    if has(obj) and not lost and obj.Type2 not in ("Length", "UpToFace"):
        mark(obj, False)                # another End Condition was picked
    if not lost and not has(obj):
        return False
    changed = _set(obj)
    if changed is None and has(obj) and obj.Type2 != "UpToFirst":
        obj.Type2 = changed = "UpToFirst"       # nothing is there any more: FreeCAD says so
    if not changed:
        return False
    mark(obj, True)
    obj.recompute()
    if obj.Type2 == "UpToFace" and "Invalid" in obj.State:      # (faces lying on each other)
        return False
    obj.purgeTouched()
    for call in list(_listeners):
        call(obj)
    return True


def _look(obj):
    """follow() for a feature that needs it, unless it is just being built on the way to something else."""
    if obj.TypeId not in TYPES or not hasattr(obj, "Type2") or obj.Type2 != "UpToFirst" and not has(obj) or not on():
        return False
    from . import autoslack, importcheck, rollbackhold, uptoends
    key = obj.Document.Name, obj.Name
    if key in _busy or autoslack._busy(obj.Document) or importcheck._half_done(obj) or uptoends.busy(obj) \
            or obj.Document.Name in rollbackhold.building:
        return False
    _busy.add(key)
    try:
        return follow(obj)
    finally:
        _busy.discard(key)


class _Watch(object):
    def slotRecomputedObject(self, obj):
        try:
            _look(obj)
        except Exception as err:
            _fw_log("nextside2.py:recomputed", err)

    def slotRecomputedDocument(self, doc):
        """FreeCAD tells of a feature that failed only here, after the whole rebuild."""
        try:
            built = [obj for obj in doc.findObjects("PartDesign::ProfileBased") if "Invalid" in obj.State and _look(obj)]
            for obj in built:           # FreeCAD left out what comes after them, and calls it up to date
                for later in obj.InList:
                    if later.TypeId not in ("PartDesign::Body", "App::Part"):
                        later.touch()
            if built and any("Touched" in obj.State for obj in doc.Objects) and App.GuiUp:
                from PySide import QtCore
                QtCore.QTimer.singleShot(0, lambda name=doc.Name: _rest(name))
        except Exception as err:
            _fw_log("nextside2.py:rebuilt", err)


def _rest(name):
    """What comes after such a feature was not rebuilt with it."""
    if name in App.listDocuments():
        App.getDocument(name).recompute()


_watch = []


def install():
    if not _watch:
        _watch.append(_Watch())
        App.addDocumentObserver(_watch[0])
