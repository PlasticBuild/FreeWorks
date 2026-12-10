# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: DimXpert / MBD dimensions are associative. Change the model (a hole's diameter, a slab's
thickness, a hole moved) and, at the rebuild, each size, location and angle dimension shows its new value; its
tolerance, prefix, box and the rest of its text stay as they were.

Before this an annotation kept the number it was made with: the PMI object's execute did nothing, so a hole
changed from 10 to 12 went on reading "10 ±0.1".

How: an annotation is recomputed whenever the part it is on is (its References link it). Its value is measured
again the way it was made: a Size (Basic Size, Pattern Feature) from its face (diameter, radius, width,
thickness, drafted width, as mbd.size_dimension), a Location (Basic Location) as the distance between its two
items (mbd.distance), an Angle as mbd.angle. Only an annotation whose stored value matched that measure when it
was first checked is followed (it is marked SWFollowsModel); a chain location measured along a datum direction,
a polar bolt circle or a stack is left as it is. The number in its text is replaced in place, in the precision it
was written in, so a tolerance type, a fit or a prefix the Dimension PM gave it stays.

Off by default until the PC check passes: Preferences parameter "MBDFollowsModel" (Mod/FreeWorks/MBD) = True.
install() (mbd.py calls it when it loads) wraps mbd.PMI.execute.
"""

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/MBD"
PARAM = "MBDFollowsModel"
MARK = "SWFollowsModel"
SIZED = ("Size", "BasicSize", "Pattern")
LOCATED = ("Location", "BasicLocation")

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, False)
    except Exception:
        return False


def _refs(o):
    out = []
    for ref, subs in getattr(o, "References", []) or []:
        for s in (subs if isinstance(subs, (list, tuple)) else [subs]):
            out.append((ref, s))
    return out


def measure(M, o):
    """o's value measured on the model as it is now, the way its kind was made; None when it can't be."""
    refs = _refs(o)
    if not refs:
        return None
    if o.Kind in SIZED:
        obj, sub = refs[0]
        f = M._el(obj, sub)
        if f.ShapeType != "Face":
            return None
        if f.Surface.TypeId == "Part::GeomCylinder" and abs(f.ParameterRange[1] - f.ParameterRange[0]) < 6.0 and \
                not M._is_hole(obj.Shape, f):
            return float(f.Surface.Radius)          # a fillet: by its radius
        value, _prefix, _what = M.size_of(f)
        if value is not None:
            return float(value)
        t = M.thickness(obj.Shape, f)
        if t is not None:
            return float(t[0])
        dr = M.drafted(obj.Shape, f)
        return float(dr[0]) if dr is not None else None
    if len(refs) != 2:
        return None                                 # a bolt circle, a stack: not followed
    a, b = M._el(*refs[0]), M._el(*refs[1])
    if o.Kind in LOCATED:
        return float(M.distance(a, b))
    if o.Kind == "Angle":
        return float(M.angle(a, b))
    return None


def _formats(M, o, old, new):
    """(old text, new text) pairs of the number, most likely first."""
    out = []
    if o.Kind == "Angle":
        out.append(("%.1f" % old, "%.1f" % new))
    try:
        out.append((M._num(old), M._num(new)))
    except Exception as error:
        _fw_log("mbdfollow num", error)
    for n in range(6, -1, -1):
        out.append(("%.*f" % (n, old), "%.*f" % (n, new)))
    return out


def retext(M, o, old, new):
    """The number old in o's text (and its AutoText) written as new. True when the text changed."""
    text = str(o.Text or "")
    for a, b in _formats(M, o, old, new):
        if a and a in text and a != b:
            o.Text = text.replace(a, b, 1)
            auto = str(getattr(o, "AutoText", "") or "")
            if a in auto:
                o.AutoText = auto.replace(a, b, 1)
            return True
    return False


def _mark(o):
    if MARK not in o.PropertiesList:
        o.addProperty("App::PropertyBool", MARK, "PMI", "Its value is measured again when the model changes")
        o.setEditorMode(MARK, 2)
    setattr(o, MARK, True)


def follow(M, o):
    """o's value (and the number in its text) measured again. Returns True when it changed."""
    if o.Kind not in SIZED + LOCATED + ("Angle",):
        return False
    new = measure(M, o)
    if new is None:
        return False
    old = float(o.Value)
    if not getattr(o, MARK, False):
        if abs(new - old) < 1e-6:
            _mark(o)                                # made by this measure: followed from now on
        return False
    if abs(new - old) < 1e-9:
        return False
    retext(M, o, old, new)
    o.Value = new
    return True


def install(M):
    if getattr(M, "_fw_follow", False):
        return
    exec0 = M.PMI.execute

    def execute(self, obj, _exec0=exec0):
        out = _exec0(self, obj)
        if enabled() or getattr(obj, MARK, False):
            try:
                follow(M, obj)
            except Exception as error:
                _fw_log("mbdfollow execute", error)     # a reference gone: mbd.dangling shows it
        return out
    M.PMI.execute = execute
    M._fw_follow = True
