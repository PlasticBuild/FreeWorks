# SPDX-License-Identifier: LGPL-2.1-or-later
"""Through All on a boss: as far as the part goes.

FreeCAD's own "To last" goes up to the last face that lies over the sketch. Beside the tallest piece of a part nothing
lies over it and the boss fails; under a low roof beside a tower it stops at the roof. SOLIDWORKS goes through all
existing geometry: the boss ends flat where the part before it ends.

Such a boss is kept as a plain depth that follows the part. The hidden property SWThroughAll says which directions do:
"1", "2", "12", or "both" for Through All - Both, whose two directions share one draft.
"""
import FreeCAD as App

PROP = "SWThroughAll"
SWITCH = "BossThroughAll"       # Mod/FreeWorks: off = FreeCAD's own "To last" for new bosses
LENGTHS = ("Length", "Length2")
MOVES = ("Reversed", "StartType", "StartOffset", "StartReference", "Direction", "UseCustomVector", "ReferenceAxis",
         "Profile", "BaseFeature", "SideType", "TaperAngle", PROP)
_busy = set()
_listeners = []


def _fw_log(site, err):
    App.Console.PrintLog("FreeCAD: %s: %s\n" % (site, err))


def enabled():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(SWITCH, True)


def listen(call):
    """call(feature) runs whenever the depths of a feature followed the part."""
    _listeners.append(call)


def unlisten(call):
    if call in _listeners:
        _listeners.remove(call)


def ways(obj):
    return getattr(obj, PROP, "") if obj is not None else ""


def both(obj):
    """Whether obj is a boss that goes Through All - Both."""
    return ways(obj) == "both" and obj.SideType == "Two sides"


def has(obj, n=1):
    """Whether Direction n of obj goes Through All this way."""
    kept = ways(obj)
    if not kept or (n == 2 and obj.SideType != "Two sides"):
        return False
    return (kept == "both" or str(n) in kept) and getattr(obj, "Type2" if n == 2 else "Type") == "Length"


def owns(obj, prop):
    """Whether prop is a depth nobody typed: it is no dimension of the feature."""
    return prop in LENGTHS and has(obj, LENGTHS.index(prop) + 1)


def mark(obj, kept):
    if PROP not in obj.PropertiesList:
        if not kept:
            return
        obj.addProperty("App::PropertyString", PROP, "FreeCAD", "Directions that go through all of the part")
        obj.setPropertyStatus(PROP, "Hidden")
    if getattr(obj, PROP) != kept:
        setattr(obj, PROP, kept)


def set_way(obj, n, on):
    """Direction n alone goes Through All, or no longer does."""
    kept = {w for w in ways(obj) if w in "12"}
    (kept.add if on else kept.discard)(str(n))
    mark(obj, "".join(sorted(kept)))


def _driven(obj, prop):
    return any(path.lstrip(".") == prop for path, _text in obj.ExpressionEngine)


def can_be(obj, n=1, two=False):
    """Whether this boss may be kept so. n: the direction; two: both of them."""
    if obj is None or obj.TypeId != "PartDesign::Pad" or not enabled() or reach(obj) is None:
        return False
    return not any(_driven(obj, prop) for prop in (LENGTHS if two else LENGTHS[n - 1:n]))


def _start(obj, d, up):
    from . import uptoends
    at = uptoends.start_of(obj, d)
    if at is None:
        import Part
        ref = obj.StartReference
        if not ref or ref[0] is None:
            return None
        shape = Part.getShape(ref[0], (list(ref[1]) or [""])[0], needSubElement=True)
        if not shape.Faces:
            return None
        at = shape.Faces[0].CenterOfMass.dot(up)
    return at


def reach(obj):
    """(depth of Direction 1, depth of Direction 2) up to where the part before obj ends, or None."""
    from . import upbody, uptoends
    base = getattr(obj, "BaseFeature", None)
    d = upbody.own_direction(obj)
    if base is None or base.Shape.isNull() or d is None:
        return None
    up = uptoends.rise(obj, d)
    start = _start(obj, d, up)
    if start is None:
        return None
    low, high = uptoends._reach(base.Shape, up)
    return max(high - start, 0.0), max(start - low, 0.0)


def follow(obj):
    """Give obj the depths the part has now. True when they changed."""
    key = (obj.Document.Name, obj.Name)
    if not ways(obj) or key in _busy:
        return False
    far = reach(obj)
    if far is None:
        return False
    changed = False
    _busy.add(key)
    try:
        for n in (1, 2):
            if has(obj, n) and abs(float(getattr(obj, LENGTHS[n - 1])) - far[n - 1]) > 1e-7:
                setattr(obj, LENGTHS[n - 1], far[n - 1])
                changed = True
        if both(obj) and abs(float(obj.TaperAngle) - float(obj.TaperAngle2)) > 1e-9:
            obj.TaperAngle2 = float(obj.TaperAngle)
            changed = True
    finally:
        _busy.discard(key)
    if changed:
        for call in list(_listeners):
            call(obj)
    return changed


class _Watch:
    def slotChangedObject(self, obj, prop):
        if prop not in MOVES or getattr(obj, "TypeId", "") != "PartDesign::Pad" or not ways(obj):
            return
        doc = obj.Document
        from . import draftends, uptoends
        if doc.Restoring or getattr(doc, "Transacting", False) or draftends.busy(obj) or uptoends.busy(obj):
            return
        try:
            follow(obj)
        except Exception as err:
            _fw_log("bossthrough.py:changed", err)

    def slotRecomputedObject(self, obj):
        """The part before the boss, or its sketch, was just rebuilt; the boss comes later in the same rebuild."""
        for user in obj.InList:
            if user.TypeId == "PartDesign::Pad" and ways(user):
                try:
                    follow(user)
                except Exception as err:
                    _fw_log("bossthrough.py:recomputed", err)


WATCH = [None]


def install():
    if WATCH[0] is None:
        WATCH[0] = _Watch()
        App.addDocumentObserver(WATCH[0])
