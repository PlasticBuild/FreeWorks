# SPDX-License-Identifier: LGPL-2.1-or-later
"""Draft on an extrude for every End Condition.

FreeCAD tapers an extrude only over a plain depth. With Up To Surface, Offset From Surface, Up To Vertex, Up To Body
and Up To Next it leaves the taper out without a word, and a Through All cut is made twice as long as the part is
big, so an inward draft of a few degrees comes to a point far below the part and the whole cut is refused.

For a side with one of those ends the angle is kept in SWDraftAngle (SWDraftAngle2 for Direction 2), signed as
TaperAngle is: more than 0 is outward. FreeCAD's own TaperAngle stays 0 there, so its straight extrude always
succeeds. Right after that rebuild, before anything that uses the feature is rebuilt, the depth it reached is
measured and the same feature is computed once more over that plain depth with the taper. Its own settings are put
back at once: the feature stays Through All, Up To Surface and so on, and follows the part as before.

Up to a slanted, round or stepped face, with a direction of its own and from a picked face, the taper runs past the end
and is split there (uptoends.build). When that does not work, because the drafted outline gets wider than a round face
for example, the extrude stays straight and unmet() says why.
"""
import FreeCAD as App

from . import throughboth

TYPES = ("PartDesign::Pad", "PartDesign::Pocket")
PROPS = ("SWDraftAngle", "SWDraftAngle2")
TAPERS = ("TaperAngle", "TaperAngle2")
ENDS = ("Type", "Type2")
LENGTHS = ("Length", "Length2")
NUMBERS = LENGTHS + TAPERS + ("StartOffset",)
SWITCH = "DraftAllEnds"         # Mod/FreeWorks: off = FreeCAD's own taper only
SHAPED = "DraftShapedEnds"      # off = no draft where the end is slanted, round or stepped
ROUND_END = "the end it goes up to is not flat and square to the direction"
TURNED = "it goes along its sketch"
ROUND_START = "it starts on a round face"
_busy = set()
_unmet = {}                     # (document, feature) -> why its draft is left out
_listeners = []


def _fw_log(site, err):
    App.Console.PrintLog("FreeCAD: %s: %s\n" % (site, err))


def enabled():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(SWITCH, True)


def _number(value):
    return float(getattr(value, "Value", value))


def plain(obj, n=1):
    """Whether Direction n ends at a plain depth, where FreeCAD's own taper works."""
    if n == 2 and getattr(obj, "SideType", "") == "Two sides":
        # slanted, with Direction 1 up to a body, FreeCAD refuses a taper ("Solids are not Processed")
        return obj.Type2 == "Length" and (obj.Type != "UpToShape" or _square(obj))
    return obj.Type == "Length"


def _own(obj, n):
    return _number(getattr(obj, PROPS[n - 1], 0.0))


def angle(obj, n=1):
    """Direction n's draft in degrees as the page shows it: more than 0 is outward, 0 is off."""
    native = _number(getattr(obj, TAPERS[n - 1], 0.0))
    if plain(obj, n):
        return native
    own = _own(obj, n)
    if abs(own) > 1e-9:
        return own
    # a Through All made before this module: FreeCAD tapers it by itself. Its other ends never did.
    return native if (obj.Type2 if n == 2 and obj.SideType == "Two sides" else obj.Type) == "ThroughAll" else 0.0


def _set_own(obj, n, value):
    name = PROPS[n - 1]
    if name not in obj.PropertiesList:
        if abs(value) < 1e-9:
            return
        obj.addProperty("App::PropertyFloat", name, "FreeCAD", "Draft of Direction %d for its End Condition" % n)
        obj.setPropertyStatus(name, "Hidden")
    if abs(_own(obj, n) - value) > 1e-12:
        setattr(obj, name, value)


def _set_native(obj, n, value):
    if abs(_number(getattr(obj, TAPERS[n - 1])) - value) > 1e-12:
        setattr(obj, TAPERS[n - 1], value)


def set_angle(obj, value, n=1):
    """Give Direction n this draft (degrees, more than 0 outward), wherever its End Condition needs it kept."""
    if plain(obj, n) or not enabled():
        _set_own(obj, n, 0.0)
        _set_native(obj, n, value)
    else:
        _set_native(obj, n, 0.0)
        _set_own(obj, n, value)


def _formula(obj, name):
    return next((e[1] for e in obj.ExpressionEngine if e[0].lstrip(".") == name), None)


def _moved(obj, n):
    """Direction n has another End Condition: its draft goes where that one needs it. True when it moved."""
    if plain(obj, n):
        value = _own(obj, n)
        if abs(value) < 1e-9:
            return False
        _set_own(obj, n, 0.0)
        _set_native(obj, n, value)
        return True
    value = _number(getattr(obj, TAPERS[n - 1]))
    if abs(value) < 1e-9 or _formula(obj, TAPERS[n - 1]) is not None or not enabled():
        return False
    _set_native(obj, n, 0.0)
    _set_own(obj, n, value)
    return True


def listen(call):
    """call(feature) runs whenever a draft moved between FreeCAD's property and ours."""
    _listeners.append(call)


def unlisten(call):
    if call in _listeners:
        _listeners.remove(call)


def unmet(obj):
    """Why the feature's draft is not in its shape, or None."""
    return _unmet.get((obj.Document.Name, obj.Name))


def busy(obj):
    """Whether the feature is being computed for its draft just now: its settings and shape are not the final ones."""
    return (obj.Document.Name, obj.Name) in _busy


def pending(obj):
    """Whether its draft still has to be made: other observers see the straight shape first, then the drafted one."""
    return enabled() and not getattr(obj, "Suppressed", False) and bool(_sides(obj)) and not unmet(obj)


def _tool(obj):
    """What the feature adds or takes away, in its body's coordinates (FreeCAD keeps it in the feature's own)."""
    tool = obj.AddSubShape.copy()
    if not tool.isNull():
        tool.Placement = obj.Placement.multiply(tool.Placement)
    return tool


def _along(shape, d, tight=False):
    """(least, most) of the shape along d."""
    turned = shape.copy()
    turned.Placement = App.Placement(App.Vector(), App.Rotation(d, App.Vector(0, 0, 1))).multiply(shape.Placement)
    box = turned.optimalBoundingBox(False) if tight else turned.BoundBox
    return box.ZMin, box.ZMax


def _corners(shape, d):
    """The same from the corners of the shape's own box: never too little, and quick for any part."""
    box = shape.BoundBox
    along = [App.Vector(x, y, z).dot(d) for x in (box.XMin, box.XMax) for y in (box.YMin, box.YMax)
             for z in (box.ZMin, box.ZMax)]
    return min(along), max(along)


def _straight(obj, d):
    """(least, most) of the straight extrude along d when both its ends are flat and square to d, else None."""
    tool = _tool(obj)
    if tool.isNull() or not tool.Faces:
        return None
    ends = {}
    for face in tool.Faces:
        if face.Surface.TypeId != "Part::GeomPlane" or abs(abs(face.Surface.Axis.dot(d)) - 1.0) > 1e-9:
            continue
        at = round(face.CenterOfMass.dot(d), 5)
        ends[at] = ends.get(at, 0.0) + face.Area
    if len(ends) < 2:
        return None
    low, high = min(ends), max(ends)
    size = ends[low] * (high - low)
    if abs(ends[low] - ends[high]) > 1e-6 * ends[low] or abs(tool.Volume - size) > 1e-6 * size:
        return None             # something of it ends elsewhere: a round, slanted or stepped end
    return low, high


def _depths(obj, d, tight):
    """[depth of Direction 1, depth of Direction 2] over which the taper runs, or None."""
    reach = _straight(obj, d) if _square(obj) else None
    if reach is None:
        return None
    both = obj.SideType != "One side"
    start = _plane(obj, d) if both else reach[0]
    if start is None:
        return None
    out = []
    for n, end, sign in ((1, obj.Type, 1.0), (2, obj.Type2 if obj.SideType == "Two sides" else obj.Type, -1.0)):
        if n == 2 and not both:
            break
        if end == "ThroughAll":
            base = obj.BaseFeature
            if base is None or base.Shape.isNull():
                return None
            low, high = _along(base.Shape, d, True) if tight else _corners(base.Shape, d)
            far = high - start if n == 1 else start - low
            far = max(far, 0.0)
            far += max(0.01, 0.002 * far)           # just past the part, so no skin is left at its far side
        else:
            far = reach[1] - start if n == 1 else start - reach[0]
        if far < 1e-6:
            return None
        out.append(far)
    return out


def _plane(obj, d):
    """Where along d both directions start, or None when that is a picked face."""
    kind = getattr(obj, "StartType", "Profile plane")
    if kind == "Reference":
        return None
    from . import upbody
    at = upbody.profile_shape(obj).Vertexes[0].Point.dot(d)     # (a binder's Placement does not say where its shape is)
    return at + float(obj.StartOffset) if kind == "Offset" else at      # FreeCAD's offset goes the extrude's way


def _backwards(obj, d):
    """Whether a one-sided extrude goes against d: FreeCAD goes to a face behind the sketch whatever the direction says,
    but a plain depth always goes along d."""
    if obj.SideType != "One side" or obj.Type == "ThroughAll":
        return False
    from . import uptoends
    tool, up = _tool(obj), uptoends.rise(obj, d)
    start = uptoends.start_of(obj, d)
    if start is None and obj.StartReference and obj.StartReference[0]:
        import Part
        face = Part.getShape(obj.StartReference[0], (list(obj.StartReference[1]) or [""])[0], needSubElement=True)
        start = face.CenterOfMass.dot(up)
    if tool.isNull() or start is None:
        return False
    low, high = uptoends._reach(tool, up)
    return start - low > high - start


def _straighten(obj):
    """The feature once more as FreeCAD makes it without a draft."""
    from . import uptoends
    for name in TAPERS:
        setattr(obj, name, 0.0)
    obj.recompute()
    if uptoends.enabled():
        uptoends.check(obj)


def _square(obj):
    if getattr(obj, "UseCustomVector", False):
        return False
    axis = getattr(obj, "ReferenceAxis", None)
    return not (axis and axis[0] is not None and (list(axis[1]) or [""])[0] not in ("N_Axis", ""))


def _sides(obj):
    """The directions whose draft this module has to make."""
    sides = [1] if abs(_own(obj, 1)) > 1e-9 and not plain(obj, 1) else []
    if throughboth.is_on(obj):
        return sides and [1, 2]         # one draft for both
    if obj.SideType == "Two sides" and abs(_own(obj, 2)) > 1e-9 and not plain(obj, 2):
        sides.append(2)
    return sides


def _plain_result(obj, depths, tapers):
    """The feature computed once over plain depths. True when that worked."""
    obj.Type = "Length"
    obj.Length = depths[0]
    obj.TaperAngle = tapers[0]
    if len(depths) > 1:
        obj.SideType = "Two sides"
        obj.Type2 = "Length"
        obj.Length2 = depths[1]
        obj.TaperAngle2 = tapers[1]
    obj.recompute()
    return obj.isValid()


def make(obj):
    """Give the feature, just rebuilt straight, the draft of its sides."""
    key = (obj.Document.Name, obj.Name)
    sides = [] if getattr(obj, "Suppressed", False) else _sides(obj)
    if not sides:
        _unmet.pop(key, None)
        return
    from . import upbody, uptoends
    d = upbody.own_direction(obj)
    why = TURNED if d is None else None
    names = ENDS + NUMBERS + ("SideType", "Reversed", "AlongSketchNormal")
    kept = {name: (_number(getattr(obj, name)) if name in NUMBERS else getattr(obj, name)) for name in names}
    formulas = [(name, text) for name, text in ((name, _formula(obj, name)) for name in names) if text is not None]
    tapers = [_own(obj, n) if n in sides else kept[TAPERS[n - 1]] for n in (1, 2)]
    if obj.SideType == "Symmetric" or throughboth.is_on(obj):
        tapers[1] = tapers[0]
    done = left = False
    made = None
    _busy.add(key)
    try:
        for name, _text in formulas:
            obj.setExpression(name, None)       # a depth driven by an equation would come back in the middle
        if why is None:
            if any(abs(kept[name]) > 1e-9 for name in TAPERS):
                _straighten(obj)                # the other direction's own taper: the reach is measured without it
            if _backwards(obj, d):
                uptoends.turn_round(obj)
                d = -d
            for tight in (False, True):
                depths = _depths(obj, d, tight)
                if depths is None:
                    if App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(SHAPED, True):
                        made = uptoends.build(obj, d, tapers)
                        left = isinstance(made, str)
                        if left and any(f.Surface.TypeId != "Part::GeomPlane" for f in upbody.profile_shape(obj).Faces):
                            made = ROUND_START
                    why = made if left else None if made else ROUND_END
                    break
                done = _plain_result(obj, depths, tapers)
                if done or tight or "ThroughAll" not in (kept["Type"], kept["Type2"]):
                    break
                # refused: the part's box may be longer than the part. Once more over the part itself.
                _restore(obj, kept)
                _straighten(obj)
    finally:
        try:
            _restore(obj, kept)
            for name, text in formulas:
                obj.setExpression(name, text)
            if left:
                obj.recompute()                 # the straight extrude again
                uptoends.mark(obj, uptoends.check(obj))
                done = obj.isValid()
            elif made:
                uptoends.give(obj, made)
                uptoends.mark(obj, "")
                done = True
        finally:
            _busy.discard(key)
    if done:
        obj.purgeTouched()
    if why is None:
        _unmet.pop(key, None)
    elif _unmet.get(key) != why:
        _unmet[key] = why
        App.Console.PrintWarning("%s: its draft is left out, because %s.\n" % (obj.Label, why))


def _restore(obj, kept):
    for name, value in kept.items():
        now = getattr(obj, name)
        if (_number(now) if name in NUMBERS else now) != value:
            setattr(obj, name, value)


class _Watch:
    def slotChangedObject(self, obj, prop):
        if prop not in ("Type", "Type2", "SideType", "UseCustomVector", "ReferenceAxis") or \
                getattr(obj, "TypeId", "") not in TYPES:
            return
        doc = obj.Document
        from . import uptoends          # (it computes the feature over plain depths for a moment too)
        if (doc.Name, obj.Name) in _busy or uptoends.busy(obj) or doc.Restoring or getattr(doc, "Transacting", False):
            return
        try:
            moved = _moved(obj, 1)
            if getattr(obj, "SideType", "") == "Two sides":
                moved = _moved(obj, 2) or moved
            if moved:
                for call in list(_listeners):
                    call(obj)
        except Exception as err:
            _fw_log("draftends.py:changed", err)

    def slotRecomputedObject(self, obj):
        from . import uptoends
        if getattr(obj, "TypeId", "") not in TYPES or (obj.Document.Name, obj.Name) in _busy or uptoends.busy(obj):
            return
        try:
            if obj.isValid() and enabled():
                make(obj)
        except Exception as err:
            _fw_log("draftends.py:recomputed", err)

    def slotDeletedDocument(self, doc):
        for key in [k for k in _unmet if k[0] == doc.Name]:
            del _unmet[key]


WATCH = [None]


def install():
    if WATCH[0] is None:
        WATCH[0] = _Watch()
        App.addDocumentObserver(WATCH[0])
