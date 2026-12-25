# SPDX-License-Identifier: LGPL-2.1-or-later
"""interfthreads-050: Interference Detection > Options > Create matching cosmetic threads folder.

SolidWorks (Interference Detection PropertyManager, Options): Create matching cosmetic threads folder. An
interference between two components whose cosmetic threads match (a threaded shaft in a tapped hole of the same
size, on the same axis, the interference inside the threads) is put in a "Matching cosmetic threads" folder of
the Results instead of the main list, as a fastener's is put in the Fasteners folder. Threads that do not match
(another size or pitch) stay in the main list.

FreeWorks before: the option was missing; a bolt in a tapped hole always showed as an interference in the list
(or in Fasteners).

Threads read: FreeWorks cosmetic threads (Insert > Annotations > Cosmetic Thread), FreeCAD's Hole features
that are threaded but not modelled (Threaded on, Model thread off: the hole carries a cosmetic thread), and
Toolbox screws and nuts whose Thread Display is Cosmetic or Schematic (r2).

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/InterferenceCosmeticThreads (bool). No restart.
Hook: interferencepm's panel adds the check box and the folder when the switch is on.
"""

import json
import re

import FreeCAD as App

from . import holethreads

V = App.Vector
PARAM = "InterferenceCosmeticThreads"
FOLDER = "Matching cosmetic threads"
AXIS_TOL = 0.05            # mm: two threads this close to one axis are on the same axis
DIA_TOL = 0.01             # mm
PITCH_TOL = 1e-3           # mm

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
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


# ============================================================================= the threads of a part
def _linked(comp):
    obj = comp
    for _ in range(8):
        nxt = getattr(obj, "LinkedObject", None)
        if nxt is None or nxt is obj:
            break
        obj = nxt
    try:
        from . import asmfeature
        obj = asmfeature.source(obj)
    except Exception as _fw_err:
        _fw_log("interfthreads:source", _fw_err)
    return obj


def _part_threads(part):
    """Threads of the part's document, in that document's coordinates: dicts of centre, direction, length,
    major, pitch, internal."""
    out = []
    doc = getattr(part, "Document", None)
    if doc is None:
        return out
    with holethreads.one_look():
        for o in doc.Objects:
            try:
                if getattr(o, "SWStyleKind", "") == "CosmeticThread":
                    out.extend(_cosmetic(o))
                    continue
                threads = holethreads.of(o)          # an Advanced Hole's taps, the copies of a pattern or mirror
                for thread in threads:
                    out.extend(_cosmetic(thread))
                if threads:
                    continue
                if o.TypeId == "PartDesign::Hole" and getattr(o, "Threaded", False) and not getattr(o, "ModelThread", False):
                    out.extend(_hole(o))
            except Exception as _fw_err:
                _fw_log("interfthreads:read", _fw_err)
    return out


def _body_placement(o):
    """Where the body of o stands: a thread's place and the faces of a hole are in the body's coordinates, whatever
    placement the feature itself has (that of the sketch the part began with)."""
    try:
        body = o.getParentGeoFeatureGroup()
        return body.getGlobalPlacement() if body is not None else App.Placement()
    except Exception:
        return App.Placement()


def _cosmetic(o):
    if getattr(o, "Suppressed", False):
        return []
    info = json.loads(getattr(o, "ThreadInfo", "") or "{}")
    if not info:
        return []
    from . import cosmeticthread as ct
    internal = bool(info["internal"])
    if o.Standard == "None":
        # Diameter is the other diameter: the minor on a shaft (major = face), the major in a hole
        major = o.Diameter.Value if internal else 2.0 * info["radius"]
        pitch = 0.0
    else:
        found = ct.size(o.Standard, o.Size)
        if found is None:
            return []
        major, pitch = found
    plc = _body_placement(o)
    c = plc.multVec(V(*info["centre"]))
    d = plc.Rotation.multVec(V(*info["direction"]))
    return [{"centre": c, "direction": d, "length": float(info["length"]), "major": major, "pitch": pitch,
             "internal": internal, "name": o.Label}]


def _assembly_threads(comp):
    """The threads of the holes the assembly itself makes in the component, as _part_threads has those of its part."""
    try:
        from . import asmthreads
        plc = _linked(comp).Placement
        return [{"centre": plc.multVec(V(*info["centre"])), "direction": plc.Rotation.multVec(V(*info["direction"])),
                 "length": info["length"], "major": 2.0 * info["other"], "pitch": info["pitch"], "internal": True, "name": name}
                for name, info in asmthreads.made_in(comp)]
    except Exception as _fw_err:
        _fw_log("interfthreads:assembly", _fw_err)
        return []


def _hole(o):
    """A threaded hole that is not modelled: each new round face of the tap drill's radius is a thread."""
    size = str(getattr(o, "ThreadSize", ""))
    m = re.match(r"\s*M\s*([0-9.]+)(?:\s*x\s*([0-9.]+))?", size)
    if not m:
        return []
    major = float(m.group(1))
    if o.Diameter.Value > major - 1e-4:
        return []                   # Remove thread: the hole has the thread's own diameter, there is no thread in it
    pitch = float(m.group(2)) if m.group(2) else float(getattr(o, "ThreadPitch", App.Units.Quantity(0)).Value or 0)
    if not pitch:
        from . import cosmeticthread as ct
        rows = [r for r in ct.METRIC if abs(r[1] - major) < DIA_TOL]
        pitch = max(r[2] for r in rows) if rows else 0.0       # the coarse pitch
    base = o.BaseFeature.Shape if getattr(o, "BaseFeature", None) is not None else None
    radius = o.Diameter.Value / 2.0
    plc = _body_placement(o)
    out = []
    for f in o.Shape.Faces:
        s = f.Surface
        if type(s).__name__ != "Cylinder" or abs(s.Radius - radius) > 1e-4:
            continue
        if base is not None and any(type(g.Surface).__name__ == "Cylinder" and abs(g.Surface.Radius - s.Radius) < 1e-6
                                    and (V(g.Surface.Center) - V(s.Center)).cross(V(s.Axis)).Length < 1e-6
                                    for g in base.Faces):
            continue
        axis = V(s.Axis)
        axis.normalize()
        ts = [(v.Point - V(s.Center)).dot(axis) for v in f.Vertexes]
        for e in f.Edges:
            for p in (e.valueAt(e.FirstParameter), e.valueAt(e.LastParameter)):
                ts.append((p - V(s.Center)).dot(axis))
        lo, hi = min(ts), max(ts)
        c = V(s.Center) + axis * lo
        out.append({"centre": plc.multVec(c), "direction": plc.Rotation.multVec(axis), "length": hi - lo,
                    "major": major, "pitch": pitch, "internal": True, "name": o.Label})
    return out


def _to_global(comp, shape_of):
    """The placement taking the part document's coordinates to where the assembly shows the component."""
    part = _linked(comp)
    try:
        g = shape_of(comp).Placement
        return g.multiply(part.Shape.Placement.inverse())
    except Exception as _fw_err:
        _fw_log("interfthreads:place", _fw_err)
        return comp.Placement


def toolbox_threads(comp, shape=None):
    """A Toolbox fastener's thread where the assembly shows it, when its Thread Display is Cosmetic or Schematic
    (Simplified: SolidWorks' Toolbox part has its cosmetic thread suppressed): a screw's shank (external), a nut's
    bore (internal). Read off the placed shape: the longest round face of the nominal diameter."""
    try:
        from . import toolbox, asmthread
        found = toolbox.info(comp)
        if not found or asmthread.mode_of(comp) == "Simplified":
            return []
        kind, size = found[0], found[1]
        if kind in toolbox.PINS or kind in toolbox.WASHERS or size not in toolbox.SIZES:
            return []
        major, pitch = toolbox.SIZES[size][0], toolbox.SIZES[size][1]
        if shape is None:
            from . import asmevaluate as ae
            shape = ae._shape(comp)
    except Exception as _fw_err:
        _fw_log("interfthreads:toolbox", _fw_err)
        return []
    best = None
    for f in shape.Faces:
        s = f.Surface
        if type(s).__name__ != "Cylinder" or abs(s.Radius - major / 2.0) > 1e-3:
            continue
        axis = V(s.Axis)
        axis.normalize()
        ts = []
        for e in f.Edges:
            for p in (e.valueAt(e.FirstParameter), e.valueAt(e.LastParameter)):
                ts.append((p - V(s.Center)).dot(axis))
        if not ts:
            continue
        lo, hi = min(ts), max(ts)
        if best is None or hi - lo > best[1] - best[0]:
            best = (lo, hi, V(s.Center), axis)
    if best is None:
        return []
    lo, hi, c, axis = best
    return [{"centre": c + axis * lo, "direction": axis, "length": hi - lo, "major": major, "pitch": pitch,
             "internal": kind in toolbox.NUTS, "name": comp.Label}]


def threads(comp, shape_of=None):
    """The component's cosmetic threads where the assembly shows them (Toolbox fasteners included)."""
    if shape_of is None:
        from . import asmevaluate as ae
        shape_of = ae._shape
    plc = _to_global(comp, shape_of)
    out = toolbox_threads(comp, shape_of(comp))
    for t in _part_threads(_linked(comp)) + _assembly_threads(comp):
        t = dict(t)
        t["centre"] = plc.multVec(t["centre"])
        t["direction"] = plc.Rotation.multVec(t["direction"])
        t["direction"].normalize()
        out.append(t)
    return out


# ============================================================================= matching
def _coaxial(a, b):
    if abs(abs(a["direction"].dot(b["direction"])) - 1.0) > 1e-6:
        return False
    off = b["centre"] - a["centre"]
    return (off - a["direction"] * off.dot(a["direction"])).Length < AXIS_TOL


def _span(t, axis, origin):
    s = (t["centre"] - origin).dot(axis)
    e = s + t["length"] * t["direction"].dot(axis)
    return min(s, e), max(s, e)


def _inside(point, a, b):
    """The point lies in the stretch where both threads run, no farther from the axis than the major radius."""
    axis, origin = a["direction"], a["centre"]
    lo = max(_span(a, axis, origin)[0], _span(b, axis, origin)[0])
    hi = min(_span(a, axis, origin)[1], _span(b, axis, origin)[1])
    t = (point - origin).dot(axis)
    r = ((point - origin) - axis * t).Length
    return lo - 1e-3 <= t <= hi + 1e-3 and r <= max(a["major"], b["major"]) / 2.0 + 1e-3


def same_size(a, b):
    if abs(a["major"] - b["major"]) > DIA_TOL:
        return False
    return not (a["pitch"] and b["pitch"]) or abs(a["pitch"] - b["pitch"]) <= PITCH_TOL


def thread_pair(ta, tb, common):
    """(internal, external) of the two components' threads that hold this interference, or None."""
    try:
        point = common.CenterOfMass if hasattr(common, "CenterOfMass") else common.BoundBox.Center
    except Exception:
        point = common.BoundBox.Center
    for a in ta:
        for b in tb:
            if a["internal"] == b["internal"] or not _coaxial(a, b):
                continue
            if _inside(V(point), a, b):
                return (a, b) if a["internal"] else (b, a)
    return None


def mark(found, shape_of=None):
    """Sets f["threads"] on each interference: "match" when the two components' cosmetic threads match and the
    interference is in them, "mismatch" when coaxial threads hold it but differ in size or pitch, else ""."""
    cache = {}

    def of(c):
        if c not in cache:
            try:
                cache[c] = threads(c, shape_of)
            except Exception as _fw_err:
                _fw_log("interfthreads:threads", _fw_err)
                cache[c] = []
        return cache[c]

    for f in found:
        f["threads"] = ""
        if f["a"] is f["b"]:
            continue
        ta, tb = of(f["a"]), of(f["b"])
        if not ta or not tb or f.get("common") is None:
            continue
        pair = thread_pair(ta, tb, f["common"])
        if pair is not None:
            f["threads"] = "match" if same_size(*pair) else "mismatch"
    return found


def matching(f):
    return f.get("threads") == "match"
